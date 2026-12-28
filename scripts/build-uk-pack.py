#!/usr/bin/env python3
"""
Builds compact, spatially tiled street-by-street parking chunks across UK Highway Authorities
outside Greater London using live official council data + Geofabrik per-county OSM GeoPackages
+ ONS December 2024 UK County & Unitary Authority boundaries:

  - 50 official Traffweb UK authorities (England & Wales — counties, cities & unitaries)
  - Bristol City Council (official ArcGIS Residents' Parking Schemes + Council Car Parks)
  - Surrey County Council (10 live 2026 ArcGIS district Parking Restriction MapServers)

Every authority is strictly clipped to its official ONS UTLA boundary polygon so uncovered
neighbouring councils (e.g. Southampton, Brighton, Edinburgh) are NEVER falsely marked as free.

Large counties (> 1,800 streets) are automatically split into tight spatial sub-tiles
(<= 1,800 streets, < 700 KB raw / < 150 KB gzipped each) for instant mobile on-demand loading.

Optional env vars:
  ONLY=portsmouth,hampshire,bristol,surrey   Build only listed authority IDs
  SKIP_EXISTING=1                            Skip authorities already present in index.json
  KEEP_TMP=1                                 Keep downloaded /tmp/uk-*.gpkg files
"""

import html as html_lib
import json
import math
import os
import re
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

OUT_DIR = "public/data/areas"
INDEX_PATH = f"{OUT_DIR}/index.json"
ONS_CACHE = "/tmp/ons-utla-2024.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"
TRAFFWEB_DTO = "2026-12-28"
MAX_TILE_SPOTS = 1800

ONS_UTLA_URL = (
    "https://services1.arcgis.com/ESMARspQHYMw9BZ9/arcgis/rest/services/"
    "Counties_and_Unitary_Authorities_December_2024_Boundaries_UK_BGC/FeatureServer/0"
)

# ==============================================================================
# UK AUTHORITY REGISTRY (grouped by Geofabrik county GPKG for 1-pass streaming)
# ==============================================================================
# Each entry: id, name, ons (list of CTYUA24NM), gpkg, kind, slug, prefix, twpzones, fallback

UK_AUTHORITIES = [
    # --- South & Home Counties ---
    {"id": "portsmouth", "name": "Portsmouth", "ons": ["Portsmouth"], "gpkg": "hampshire", "kind": "traffweb", "slug": "portsmouth", "prefix": "PO", "fallback": "Mon-Sun 08:00-18:00"},
    {"id": "hampshire", "name": "Hampshire", "ons": ["Hampshire"], "gpkg": "hampshire", "kind": "traffweb", "slug": "hants", "prefix": "HA", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "surrey", "name": "Surrey", "ons": ["Surrey"], "gpkg": "surrey", "kind": "surrey", "slug": "surrey", "prefix": "SY", "fallback": "Mon-Sat 08:30-18:30"},
    {"id": "kent", "name": "Kent", "ons": ["Kent"], "gpkg": "kent", "kind": "traffweb", "slug": "kent", "prefix": "KT", "fallback": "Mon-Sat 08:30-18:30"},
    {"id": "essex", "name": "Essex", "ons": ["Essex"], "gpkg": "essex", "kind": "traffweb", "slug": "essex", "prefix": "EX", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "southend", "name": "Southend-on-Sea", "ons": ["Southend-on-Sea"], "gpkg": "essex", "kind": "traffweb", "slug": "southend", "prefix": "SS", "fallback": "Mon-Sun 09:00-18:00"},
    {"id": "thurrock", "name": "Thurrock", "ons": ["Thurrock"], "gpkg": "essex", "kind": "traffweb", "slug": "thurrock", "prefix": "TH", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "hertfordshire", "name": "Hertfordshire", "ons": ["Hertfordshire"], "gpkg": "hertfordshire", "kind": "traffweb", "slug": "hertfordshire", "prefix": "HT", "twpzones": True, "fallback": "Mon-Sat 08:30-18:30"},
    {"id": "buckinghamshire", "name": "Buckinghamshire", "ons": ["Buckinghamshire"], "gpkg": "buckinghamshire", "kind": "traffweb", "slug": "buckinghamshire", "prefix": "BK", "twpzones": True, "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "oxfordshire", "name": "Oxfordshire", "ons": ["Oxfordshire"], "gpkg": "oxfordshire", "kind": "traffweb", "slug": "oxfordshire", "prefix": "OX", "fallback": "Mon-Sat 08:00-18:30"},
    {"id": "wokingham", "name": "Wokingham", "ons": ["Wokingham"], "gpkg": "berkshire", "kind": "traffweb", "slug": "wokingham", "prefix": "WK", "fallback": "Mon-Sat 08:00-18:00"},

    # --- South West ---
    {"id": "bristol", "name": "Bristol", "ons": ["Bristol, City of"], "gpkg": "bristol", "kind": "bristol", "slug": "bristol", "prefix": "BS", "fallback": "Mon-Fri 09:00-17:00"},
    {"id": "bcp", "name": "Bournemouth, Christchurch & Poole", "ons": ["Bournemouth, Christchurch and Poole"], "gpkg": "dorset", "kind": "traffweb", "slug": "bcp", "prefix": "BH", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "devon", "name": "Devon", "ons": ["Devon"], "gpkg": "devon", "kind": "traffweb", "slug": "devoncc", "prefix": "DV", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "plymouth", "name": "Plymouth", "ons": ["Plymouth"], "gpkg": "devon", "kind": "traffweb", "slug": "plymouth", "prefix": "PL", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "somerset", "name": "Somerset", "ons": ["Somerset"], "gpkg": "somerset", "kind": "traffweb", "slug": "somerset", "prefix": "SM", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "wiltshire", "name": "Wiltshire", "ons": ["Wiltshire"], "gpkg": "wiltshire", "kind": "traffweb", "slug": "wiltshire", "prefix": "WL", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "swindon", "name": "Swindon", "ons": ["Swindon"], "gpkg": "wiltshire", "kind": "traffweb", "slug": "swindon", "prefix": "SN", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "gloucestershire", "name": "Gloucestershire", "ons": ["Gloucestershire"], "gpkg": "gloucestershire", "kind": "traffweb", "slug": "gloucestershire", "prefix": "GL", "twpzones": True, "fallback": "Mon-Sat 08:00-18:00"},

    # --- East of England ---
    {"id": "suffolk", "name": "Suffolk", "ons": ["Suffolk"], "gpkg": "suffolk", "kind": "traffweb", "slug": "suffolk", "prefix": "SF", "fallback": "Mon-Sat 08:00-18:00"},

    # --- Midlands ---
    {"id": "nottingham", "name": "Nottingham & Notts", "ons": ["Nottingham", "Nottinghamshire"], "gpkg": "nottinghamshire", "kind": "traffweb", "slug": "nottingham", "prefix": "NG", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "leicester", "name": "Leicester", "ons": ["Leicester"], "gpkg": "leicestershire", "kind": "traffweb", "slug": "leicester", "prefix": "LE", "twpzones": True, "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "leicestershire", "name": "Leicestershire", "ons": ["Leicestershire"], "gpkg": "leicestershire", "kind": "traffweb", "slug": "leicestershire", "prefix": "LC", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "warwickshire", "name": "Warwickshire", "ons": ["Warwickshire"], "gpkg": "warwickshire", "kind": "traffweb", "slug": "warwickshire", "prefix": "CV", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "northamptonshire", "name": "Northamptonshire", "ons": ["North Northamptonshire", "West Northamptonshire"], "gpkg": "northamptonshire", "kind": "traffweb", "slug": "northamptonshire", "prefix": "NN", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "herefordshire", "name": "Herefordshire", "ons": ["Herefordshire, County of"], "gpkg": "herefordshire", "kind": "traffweb", "slug": "herefordshire", "prefix": "HR", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "shropshire", "name": "Shropshire", "ons": ["Shropshire"], "gpkg": "shropshire", "kind": "traffweb", "slug": "shropshire", "prefix": "SH", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "stoke", "name": "Stoke-on-Trent", "ons": ["Stoke-on-Trent"], "gpkg": "staffordshire", "kind": "traffweb", "slug": "stoke", "prefix": "ST", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "sandwell", "name": "Sandwell", "ons": ["Sandwell"], "gpkg": "west-midlands", "kind": "traffweb", "slug": "sandwell", "prefix": "SW", "fallback": "Mon-Sat 08:00-18:00"},

    # --- North West ---
    {"id": "manchester", "name": "Manchester", "ons": ["Manchester"], "gpkg": "greater-manchester", "kind": "traffweb", "slug": "manchester", "prefix": "MN", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "trafford", "name": "Trafford", "ons": ["Trafford"], "gpkg": "greater-manchester", "kind": "traffweb", "slug": "trafford", "prefix": "TR", "fallback": "Mon-Fri 09:00-17:00"},
    {"id": "bolton", "name": "Bolton", "ons": ["Bolton"], "gpkg": "greater-manchester", "kind": "traffweb", "slug": "bolton", "prefix": "BL", "fallback": "Mon-Sat 08:30-18:00"},
    {"id": "sefton", "name": "Sefton", "ons": ["Sefton"], "gpkg": "merseyside", "kind": "traffweb", "slug": "sefton", "prefix": "SE", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "cheshire-east", "name": "Cheshire East", "ons": ["Cheshire East"], "gpkg": "cheshire", "kind": "traffweb", "slug": "cheshireeast", "prefix": "CE", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "halton", "name": "Halton", "ons": ["Halton"], "gpkg": "cheshire", "kind": "traffweb", "slug": "halton", "prefix": "HL", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "lancashire", "name": "Lancashire", "ons": ["Lancashire"], "gpkg": "lancashire", "kind": "traffweb", "slug": "lancashire", "prefix": "LA", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "cumberland", "name": "Cumberland", "ons": ["Cumberland"], "gpkg": "cumbria", "kind": "traffweb", "slug": "cumberland", "prefix": "CA", "fallback": "Mon-Sat 08:30-18:00"},

    # --- Yorkshire & North East ---
    {"id": "leeds", "name": "Leeds", "ons": ["Leeds"], "gpkg": "west-yorkshire", "kind": "traffweb", "slug": "leeds", "prefix": "LS", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "bradford", "name": "Bradford", "ons": ["Bradford"], "gpkg": "west-yorkshire", "kind": "traffweb", "slug": "bradford", "prefix": "BD", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "calderdale", "name": "Calderdale", "ons": ["Calderdale"], "gpkg": "west-yorkshire", "kind": "traffweb", "slug": "calderdale", "prefix": "HX", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "rotherham", "name": "Rotherham", "ons": ["Rotherham"], "gpkg": "south-yorkshire", "kind": "traffweb", "slug": "rotherham", "prefix": "RH", "fallback": "Mon-Sat 08:30-18:00"},
    {"id": "york", "name": "York", "ons": ["York"], "gpkg": "north-yorkshire", "kind": "traffweb", "slug": "york", "prefix": "YO", "fallback": "Mon-Sun 00:00-24:00"},
    {"id": "north-yorkshire", "name": "North Yorkshire", "ons": ["North Yorkshire"], "gpkg": "north-yorkshire", "kind": "traffweb", "slug": "northyorks", "prefix": "NY", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "east-riding", "name": "East Riding", "ons": ["East Riding of Yorkshire"], "gpkg": "east-yorkshire-with-hull", "kind": "traffweb", "slug": "eastriding", "prefix": "ER", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "hull", "name": "Hull", "ons": ["Kingston upon Hull, City of"], "gpkg": "east-yorkshire-with-hull", "kind": "traffweb", "slug": "hull", "prefix": "HU", "fallback": "Mon-Sat 08:30-18:00"},
    {"id": "newcastle", "name": "Newcastle upon Tyne", "ons": ["Newcastle upon Tyne"], "gpkg": "tyne-and-wear", "kind": "traffweb", "slug": "newcastle", "prefix": "NE", "fallback": "Mon-Sat 08:00-18:30"},
    {"id": "sunderland", "name": "Sunderland", "ons": ["Sunderland"], "gpkg": "tyne-and-wear", "kind": "traffweb", "slug": "sunderland", "prefix": "SR", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "stockton", "name": "Stockton-on-Tees", "ons": ["Stockton-on-Tees"], "gpkg": "durham", "kind": "traffweb", "slug": "stockton", "prefix": "TS", "twpzones": True, "fallback": "Mon-Sat 08:00-18:00"},

    # --- Wales ---
    {"id": "cardiff", "name": "Cardiff", "ons": ["Cardiff"], "gpkg": "wales", "kind": "traffweb", "slug": "cardiff", "prefix": "CF", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "newport", "name": "Newport", "ons": ["Newport"], "gpkg": "wales", "kind": "traffweb", "slug": "newport", "prefix": "NP", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "caerphilly", "name": "Caerphilly", "ons": ["Caerphilly"], "gpkg": "wales", "kind": "traffweb", "slug": "caerphilly", "prefix": "CP", "fallback": "Mon-Sat 08:00-18:00"},
    {"id": "pembrokeshire", "name": "Pembrokeshire", "ons": ["Pembrokeshire"], "gpkg": "wales", "kind": "traffweb", "slug": "pembrokeshire", "prefix": "PB", "fallback": "Mon-Sat 08:00-18:00"},
]

# ==============================================================================
# HTTP / TEXT HELPERS
# ==============================================================================

def fetch_bytes(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_text(url, timeout=30):
    return fetch_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def fetch_json(url, timeout=30):
    raw = fetch_text(url, timeout=timeout).strip()
    if raw.startswith("/*") and raw.endswith("*/"):
        raw = raw[2:-2].strip()
    return json.loads(raw)


def fetch_arcgis_all(layer_url, where="1=1", out_fields="*", timeout=35):
    features = []
    offset = 0
    w_enc = urllib.parse.quote(where)
    while True:
        u = (
            f"{layer_url}/query?where={w_enc}&outFields={urllib.parse.quote(out_fields)}&outSR=4326"
            f"&f=geojson&resultOffset={offset}&resultRecordCount=1000"
        )
        data = fetch_json(u, timeout=timeout)
        batch = data.get("features") or []
        features.extend(batch)
        if len(batch) < 1000 or not data.get("properties", {}).get("exceededTransferLimit"):
            break
        offset += len(batch)
    return features


def unesc(s):
    return html_lib.unescape(html_lib.unescape(str(s or "")))


def strip_tags(s):
    txt = re.sub(r"<[^>]+>", " ", str(s or ""))
    txt = unesc(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


def norm_street(name):
    s = unesc(name).upper()
    s = re.sub(r"['’`.,]", "", s)
    s = re.sub(r"\bSAINT\b", "ST", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


# ==============================================================================
# OSGB36 (EPSG:27700) -> WGS84 (EPSG:4326) (Airy 1830 / GRS80 Helmert)
# ==============================================================================

_AIRY_A, _AIRY_B = 6377563.396, 6356256.909
_AIRY_E2 = 1.0 - (_AIRY_B * _AIRY_B) / (_AIRY_A * _AIRY_A)
_GRS_A, _GRS_B = 6378137.0, 6356752.3141
_GRS_E2 = 1.0 - (_GRS_B * _GRS_B) / (_GRS_A * _GRS_A)
_F0 = 0.9996012717
_LAT0 = math.radians(49.0)
_LON0 = math.radians(-2.0)
_N0, _E0 = -100000.0, 400000.0
_N_AIRY = (_AIRY_A - _AIRY_B) / (_AIRY_A + _AIRY_B)
_TX, _TY, _TZ = 446.448, -125.157, 542.060
_S = -20.4894e-6
_RX = math.radians(0.1502 / 3600.0)
_RY = math.radians(0.2470 / 3600.0)
_RZ = math.radians(0.8421 / 3600.0)


def _meridional_arc(lat):
    n = _N_AIRY
    n2 = n * n
    n3 = n2 * n
    dlat = lat - _LAT0
    slat = lat + _LAT0
    return _AIRY_B * _F0 * (
        (1 + n + 1.25 * n2 + 1.25 * n3) * dlat
        - (3 * n + 3 * n2 + 2.625 * n3) * math.sin(dlat) * math.cos(slat)
        + (1.875 * n2 + 1.875 * n3) * math.sin(2 * dlat) * math.cos(2 * slat)
        - (35.0 / 24.0) * n3 * math.sin(3 * dlat) * math.cos(3 * slat)
    )


def osgb36_to_wgs84(E, N):
    lat = _LAT0 + (N - _N0) / (_AIRY_A * _F0)
    for _ in range(12):
        M = _meridional_arc(lat)
        if abs(N - _N0 - M) < 1e-6:
            break
        lat += (N - _N0 - M) / (_AIRY_A * _F0)
    sin_lat, cos_lat, tan_lat = math.sin(lat), math.cos(lat), math.tan(lat)
    nu = _AIRY_A * _F0 / math.sqrt(1 - _AIRY_E2 * sin_lat * sin_lat)
    rho = _AIRY_A * _F0 * (1 - _AIRY_E2) / ((1 - _AIRY_E2 * sin_lat * sin_lat) ** 1.5)
    eta2 = nu / rho - 1
    dE = E - _E0
    sec_lat = 1.0 / cos_lat
    VII = tan_lat / (2 * rho * nu)
    VIII = tan_lat / (24 * rho * nu**3) * (5 + 3 * tan_lat**2 + eta2 - 9 * tan_lat**2 * eta2)
    IX = tan_lat / (720 * rho * nu**5) * (61 + 90 * tan_lat**2 + 45 * tan_lat**4)
    X = sec_lat / nu
    XI = sec_lat / (6 * nu**3) * (nu / rho + 2 * tan_lat**2)
    XII = sec_lat / (120 * nu**5) * (5 + 28 * tan_lat**2 + 24 * tan_lat**4)
    XIIA = sec_lat / (5040 * nu**7) * (61 + 662 * tan_lat**2 + 1320 * tan_lat**4 + 720 * tan_lat**6)
    lat1 = lat - VII * dE**2 + VIII * dE**4 - IX * dE**6
    lon1 = _LON0 + X * dE - XI * dE**3 + XII * dE**5 - XIIA * dE**7
    sin1, cos1 = math.sin(lat1), math.cos(lat1)
    nu1 = _AIRY_A / math.sqrt(1 - _AIRY_E2 * sin1 * sin1)
    x1 = nu1 * cos1 * math.cos(lon1)
    y1 = nu1 * cos1 * math.sin(lon1)
    z1 = nu1 * (1 - _AIRY_E2) * sin1
    sf = 1.0 + _S
    x2 = _TX + sf * (x1 - _RZ * y1 + _RY * z1)
    y2 = _TY + sf * (_RZ * x1 + y1 - _RX * z1)
    z2 = _TZ + sf * (-_RY * x1 + _RX * y1 + z1)
    p = math.hypot(x2, y2)
    lat2 = math.atan2(z2, p * (1 - _GRS_E2))
    for _ in range(8):
        nu2 = _GRS_A / math.sqrt(1 - _GRS_E2 * math.sin(lat2) ** 2)
        lat2 = math.atan2(z2 + _GRS_E2 * nu2 * math.sin(lat2), p)
    lon2 = math.atan2(y2, x2)
    return math.degrees(lon2), math.degrees(lat2)


# ==============================================================================
# GEOMETRY / GPKG / GML HELPERS
# ==============================================================================

def parse_gpkg_wkb(blob):
    if not blob or len(blob) < 12 or blob[:2] != b"GP":
        return None
    flags = blob[3]
    env_ind = (flags >> 1) & 0x07
    env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    off = 8 + env_sizes.get(env_ind, 0)
    if off + 5 > len(blob):
        return None
    bo = "<" if blob[off] == 1 else ">"
    gtype = struct.unpack_from(bo + "I", blob, off + 1)[0]
    base_type = gtype & 0xFF
    has_z = bool(gtype & 0x80000000) or (1000 <= gtype < 2000) or (3000 <= gtype < 4000)
    has_m = bool(gtype & 0x40000000) or (2000 <= gtype < 4000)
    stride = 16 + (8 if has_z else 0) + (8 if has_m else 0)
    pos = off + 5

    def read_pts(p, n):
        pts = []
        for _ in range(n):
            x, y = struct.unpack_from(bo + "dd", blob, p)
            pts.append([round(x, 5), round(y, 5)])
            p += stride
        return pts, p

    if base_type == 2:
        n = struct.unpack_from(bo + "I", blob, pos)[0]
        pts, _ = read_pts(pos + 4, n)
        return ("LineString", pts)
    if base_type == 5:
        n_lines = struct.unpack_from(bo + "I", blob, pos)[0]
        pos += 4
        lines = []
        for _ in range(n_lines):
            lbo = "<" if blob[pos] == 1 else ">"
            pos += 5
            n = struct.unpack_from(lbo + "I", blob, pos)[0]
            pts, pos = read_pts(pos + 4, n)
            if len(pts) >= 2:
                lines.append(pts)
        return ("MultiLineString", lines)
    return None


def simplify_line(pts, max_pts=8):
    if len(pts) <= max_pts:
        return pts
    step = (len(pts) - 1) / (max_pts - 1)
    out = [pts[int(round(i * step))] for i in range(max_pts - 1)]
    out.append(pts[-1])
    return out


def point_in_ring(lon, lat, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geom(lon, lat, geom):
    t = geom["type"]
    coords = geom["coordinates"]
    if t == "Polygon":
        if not point_in_ring(lon, lat, coords[0]):
            return False
        for hole in coords[1:]:
            if point_in_ring(lon, lat, hole):
                return False
        return True
    if t == "MultiPolygon":
        for poly in coords:
            if point_in_ring(lon, lat, poly[0]):
                if not any(point_in_ring(lon, lat, h) for h in poly[1:]):
                    return True
    return False


def geom_bbox(geom):
    t = geom["type"]
    coords = geom["coordinates"]
    rings = coords if t == "Polygon" else ([r for p in coords for r in p] if t == "MultiPolygon" else [])
    lons = [pt[0] for r in rings for pt in r]
    lats = [pt[1] for r in rings for pt in r]
    if not lons:
        return None
    return [round(min(lats), 5), round(min(lons), 5), round(max(lats), 5), round(max(lons), 5)]


def simplify_ring(ring, step=3, max_pts=70):
    if len(ring) <= max_pts:
        out = [[round(pt[0], 5), round(pt[1], 5)] for pt in ring]
    else:
        eff_step = max(step, len(ring) // max_pts)
        out = [[round(pt[0], 5), round(pt[1], 5)] for pt in ring[::eff_step]]
    if out and out[0] != out[-1]:
        out.append(out[0])
    return out


def simplify_poly(geom, step=3, max_pts=70):
    if geom["type"] == "Polygon":
        return {"type": "Polygon", "coordinates": [simplify_ring(r, step, max_pts) for r in geom["coordinates"]]}
    if geom["type"] == "MultiPolygon":
        return {
            "type": "MultiPolygon",
            "coordinates": [[simplify_ring(r, step, max_pts) for r in poly] for poly in geom["coordinates"]],
        }
    return geom


def parse_gml_polygons_osgb36(fm_xml):
    def poslist_to_ring(pl_text):
        nums = [float(x) for x in pl_text.split()]
        if len(nums) < 6:
            return None
        ring = []
        for i in range(0, len(nums) - 1, 2):
            lon, lat = osgb36_to_wgs84(nums[i], nums[i + 1])
            ring.append([round(lon, 5), round(lat, 5)])
        if ring and ring[0] != ring[-1]:
            ring.append(ring[0])
        return ring if len(ring) >= 4 else None

    polys = []
    poly_blocks = re.findall(r"<gml:Polygon\b[^>]*>(.*?)</gml:Polygon>", fm_xml, re.S)
    if not poly_blocks:
        for pl in re.findall(r"<gml:posList[^>]*>(.*?)</gml:posList>", fm_xml, re.S):
            r = poslist_to_ring(pl)
            if r:
                polys.append([r])
    else:
        for pb in poly_blocks:
            ext_m = re.search(r"<gml:exterior[^>]*>.*?<gml:posList[^>]*>(.*?)</gml:posList>", pb, re.S)
            if not ext_m:
                ext_m = re.search(r"<gml:outerBoundaryIs[^>]*>.*?<gml:posList[^>]*>(.*?)</gml:posList>", pb, re.S)
            if not ext_m:
                continue
            ext_r = poslist_to_ring(ext_m.group(1))
            if not ext_r:
                continue
            rings = [ext_r]
            for int_pl in re.findall(r"<gml:(?:interior|innerBoundaryIs)[^>]*>.*?<gml:posList[^>]*>(.*?)</gml:posList>", pb, re.S):
                ir = poslist_to_ring(int_pl)
                if ir:
                    rings.append(ir)
            polys.append(rings)
    if not polys:
        return None
    if len(polys) == 1:
        return {"type": "Polygon", "coordinates": polys[0]}
    return {"type": "MultiPolygon", "coordinates": polys}


# ==============================================================================
# CANONICAL UK SCHEDULE NORMALIZER (matches timeParser.ts 100%)
# ==============================================================================

_DAY_WORDS = {
    "mon": "Mon", "monday": "Mon", "mondays": "Mon",
    "tue": "Tue", "tues": "Tue", "tuesday": "Tue", "tuesdays": "Tue",
    "wed": "Wed", "weds": "Wed", "wednesday": "Wed", "wednesdays": "Wed",
    "thu": "Thu", "thur": "Thu", "thurs": "Thu", "thursday": "Thu", "thursdays": "Thu",
    "fri": "Fri", "friday": "Fri", "fridays": "Fri",
    "sat": "Sat", "saturday": "Sat", "saturdays": "Sat",
    "sun": "Sun", "sunday": "Sun", "sundays": "Sun",
}
_DAY_TOK_SRC = r"(?:mon(?:days?)?|tues?(?:days?)?|weds?(?:nesdays?)?|thur?s?(?:days?)?|fri(?:days?)?|sat(?:urdays?)?|sun(?:days?)?)"
_DAY_SPEC_RE = re.compile(
    rf"\b({_DAY_TOK_SRC}\s*(?:(?:-|to|and|&)\s*{_DAY_TOK_SRC})(?:\s*(?:,|and|&)\s*{_DAY_TOK_SRC})*|{_DAY_TOK_SRC})\b",
    re.I,
)
_TIME_TOK_SRC = r"(?:12\s*noon|noon|midday|midnight|\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2})"
_TIME_RANGE_RE = re.compile(rf"({_TIME_TOK_SRC})\s*(?:-|to)\s*({_TIME_TOK_SRC})", re.I)


def _to_24h(tok, is_end=False):
    t = re.sub(r"\s+", "", tok.lower())
    if t in ("noon", "12noon", "midday"):
        return "12:00"
    if t == "midnight":
        return "24:00" if is_end else "00:00"
    m12 = re.match(r"^(\d{1,2})(?::(\d{2}))?(am|pm)$", t)
    if m12:
        hh = int(m12.group(1))
        mm = int(m12.group(2) or "0")
        ap = m12.group(3)
        if hh < 1 or hh > 12 or mm > 59:
            return None
        if hh == 12:
            hh = 0 if ap == "am" else 12
        elif ap == "pm":
            hh += 12
        if hh == 0 and mm == 0 and is_end:
            return "24:00"
        return f"{hh:02d}:{mm:02d}"
    m24 = re.match(r"^(\d{1,2}):(\d{2})$", t)
    if m24:
        hh = int(m24.group(1))
        mm = int(m24.group(2))
        if hh == 24 and mm == 0:
            return "24:00"
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    return None


def _norm_day_spec(ds):
    s = re.sub(r"\s+", " ", ds.lower()).strip(" .;,:-&")
    s = re.sub(r"\b(\w+)\b", lambda m: _DAY_WORDS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\s+to\s+", "-", s)
    s = re.sub(r"\s+and\s+", "-", s)
    s = re.sub(r"\s*&\s*", "-", s)
    s = re.sub(r"\s*-\s*", "-", s)
    return s.strip(" .;,:-")


def normalize_hours(raw, fallback="Mon-Sat 08:00-18:00", default_days="Mon-Sat"):
    if not raw:
        return fallback, None
    s = unesc(raw)
    s = s.replace("“", '"').replace("”", '"').replace("’", "'").replace("–", "-").replace("—", "-")
    s = re.sub(r"\s+", " ", s).strip()

    bh_hint = None
    if re.search(r"excl\.?\s*bank|not\s+xmas|except.*bank|excluding.*bank|do not apply on bank|not being a bank|except.*public", s, re.I):
        bh_hint = True
    elif re.search(r"including\s+bank|operates?\s+on\s+bank", s, re.I):
        bh_hint = False

    if re.search(r"at any time|at all times|24\s*/\s*7|24\s*hours", s, re.I):
        if not re.search(r"\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)\s*(?:-|to)\s*\d", s, re.I):
            return "Mon-Sun 00:00-24:00", bh_hint

    s = re.sub(r"\bMon_Fri\b", "Mon-Fri", s, flags=re.I)
    s = re.sub(r"\bMon_Sat\b", "Mon-Sat", s, flags=re.I)
    s = re.sub(r"\bMon_Sun\b", "Mon-Sun", s, flags=re.I)
    s = re.sub(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\.", r"\1", s, flags=re.I)
    s = re.sub(r"\bM\s*-\s*F\b", "Mon-Fri", s, flags=re.I)
    s = re.sub(r"\bM\s*-\s*Sat\b", "Mon-Sat", s, flags=re.I)
    s = re.sub(r"\bM\s*-\s*Sun\b", "Mon-Sun", s, flags=re.I)
    s = re.sub(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*['’]s\b", r"\1", s, flags=re.I)
    s = re.sub(r"\bevery\s*day\b|\ball\s*days\b|\bdaily\b|\b7\s*days\b|\bthroughout the week\b", "Mon-Sun", s, flags=re.I)
    s = re.sub(r"\bto(\d)", r"to \1", s, flags=re.I)
    s = re.sub(r"\(\s*noon\s*\)|\(\s*midday\s*\)", "", s, flags=re.I)

    s = re.sub(r"\bexcl\.?\s*bank\s*hol(?:iday)?s?\b", " ", s, flags=re.I)
    s = re.sub(r"\b(?:except|excluding|not being)\b.*$", " ", s, flags=re.I)
    s = re.sub(r"\b(?:max(?:imum)?\s*stay|no\s*return)\b[^;/]*", " ", s, flags=re.I)
    s = re.sub(r"\(\s*tariff[^)]*\)|\(\s*zone[^)]*\)|\bzone[_\s]+[a-z0-9-]+\b", " ", s, flags=re.I)
    s = re.sub(r"\bp\s*and\s*d\d*\b|\btariff[_\s]+[a-z0-9]+\b", " ", s, flags=re.I)
    s = re.sub(r"\b(?:permit\s*holders?(?:\s*only)?|resident(?:s|'s)?|business(?:es)?|payment\s*parking|pay\s*(?:&|and)\s*display|limited\s*waiting|waiting\s*limited|free\s*parking|cpz\s*parking\s*places?|parking\s*places?)\b", " ", s, flags=re.I)
    s = re.sub(r"\b(?:display\s*times?:|inclusive|operating|hours?|between|from|on|event\s*days?.*$)\b", " ", s, flags=re.I)

    s = re.sub(r"\b([01]\d|2[0-4])([0-5]\d)\b", r"\1:\2", s)
    s = re.sub(r"\b(\d{1,2})\.([0-5]\d)\b", r"\1:\2", s)
    s = re.sub(r"(\d{1,2}(?::\d{2})?)\s+(am|pm)\b", r"\1\2", s, flags=re.I)
    s = re.sub(r"\b12\s*noon\b|\bmidday\b", "noon", s, flags=re.I)
    s = re.sub(r"\b(\d{1,2}(?::\d{2})?)\s*(?:-|to)\s*(\d{1,2}(?::\d{2})?)(am|pm)\b", r"\1\3-\2\3", s, flags=re.I)

    def _fix_cross_noon(m):
        a_h = int(m.group(1).split(":")[0])
        ap1 = m.group(2).lower()
        b_h = int(m.group(3).split(":")[0])
        ap2 = m.group(4).lower()
        if ap1 == "pm" and ap2 == "pm" and a_h > b_h and a_h < 12:
            return f"{m.group(1)}am-{m.group(3)}pm"
        return m.group(0)
    s = re.sub(r"\b(\d{1,2}(?::\d{2})?)(am|pm)-(\d{1,2}(?::\d{2})?)(am|pm)\b", _fix_cross_noon, s, flags=re.I)
    s = re.sub(r"\b12noon\b", "noon", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" .;,:-/&")

    def _valid_range(a, b):
        if not a or not b or a == b:
            return False
        ah, am = map(int, a.split(":"))
        bh, bm = map(int, b.split(":"))
        if not (0 <= ah <= 23 and 0 <= am <= 59 and 0 <= bh <= 24 and 0 <= bm <= 59):
            return False
        if bh == 24 and bm != 0:
            return False
        return (ah * 60 + am) < (bh * 60 + bm)

    tokens = []
    for m in _DAY_SPEC_RE.finditer(s):
        tokens.append((m.start(), m.end(), "D", _norm_day_spec(m.group(0))))
    for m in _TIME_RANGE_RE.finditer(s):
        a = _to_24h(m.group(1), False)
        b = _to_24h(m.group(2), True)
        if _valid_range(a, b):
            tokens.append((m.start(), m.end(), "T", f"{a}-{b}"))
    tokens.sort(key=lambda x: x[0])

    if not tokens or not any(t[2] == "T" for t in tokens):
        return fallback, bh_hint
    if not any(t[2] == "D" for t in tokens):
        ts = [t[3] for t in tokens if t[2] == "T"]
        return f"{default_days} {', '.join(ts)}", bh_hint

    clauses = []
    if tokens[0][2] == "T":
        pending_t = []
        for _, _, kind, val in tokens:
            if kind == "T":
                pending_t.append(val)
            elif kind == "D":
                if pending_t:
                    clauses.append(f"{val} {', '.join(pending_t)}")
                    pending_t = []
    else:
        cur_d = None
        cur_t = []
        for _, _, kind, val in tokens:
            if kind == "D":
                if cur_d and cur_t:
                    clauses.append(f"{cur_d} {', '.join(cur_t)}")
                    cur_t = []
                cur_d = val
            elif kind == "T":
                cur_t.append(val)
        if cur_d and cur_t:
            clauses.append(f"{cur_d} {', '.join(cur_t)}")

    if clauses:
        uniq = list(dict.fromkeys(clauses))
        return "; ".join(uniq), bh_hint
    return fallback, bh_hint


# ==============================================================================
# ONS BOUNDARIES & GEOFABRIK COUNTY GPKG STREAMING
# ==============================================================================

def load_ons_boundaries(needed_names):
    """Fetch & cache official ONS Dec 2024 UK County & Unitary Authority polygons."""
    cache = {}
    if os.path.exists(ONS_CACHE):
        try:
            cache = json.load(open(ONS_CACHE))
        except Exception:
            cache = {}

    missing = [n for n in needed_names if n not in cache]
    if missing:
        print(f"Fetching {len(missing)} ONS Dec 2024 UK authority boundaries...")
        # Query in batches of 20
        for i in range(0, len(missing), 20):
            batch = missing[i : i + 20]
            where = "CTYUA24NM IN (" + ",".join("'" + n.replace("'", "''") + "'" for n in batch) + ")"
            feats = fetch_arcgis_all(ONS_UTLA_URL, where=where, out_fields="CTYUA24NM", timeout=45)
            for f in feats:
                nm = (f.get("properties") or {}).get("CTYUA24NM")
                g = f.get("geometry")
                if nm and g:
                    bb = geom_bbox(g)
                    if bb:
                        cache[nm] = {"geom": g, "bbox": bb}
        with open(ONS_CACHE, "w") as f:
            json.dump(cache, f)
    return cache


def merge_ons_geoms(ons_names, ons_cache):
    polys = []
    bbs = []
    for nm in ons_names:
        rec = ons_cache.get(nm)
        if not rec:
            continue
        g = rec["geom"]
        bbs.append(rec["bbox"])
        if g["type"] == "Polygon":
            polys.append(g["coordinates"])
        elif g["type"] == "MultiPolygon":
            polys.extend(g["coordinates"])
    if not polys:
        return None, None
    merged_geom = {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
    merged_bb = [
        min(b[0] for b in bbs),
        min(b[1] for b in bbs),
        max(b[2] for b in bbs),
        max(b[3] for b in bbs),
    ]
    return merged_geom, merged_bb


def download_county_gpkg(county):
    """Download & extract one Geofabrik UK county/nation GPKG into /tmp, returning .gpkg path."""
    gpkg_dir = f"/tmp/uk-gpkg-{county}"
    zip_path = f"/tmp/uk-gpkg-{county}.zip"
    if os.path.isdir(gpkg_dir):
        for fn in os.listdir(gpkg_dir):
            if fn.endswith(".gpkg"):
                return os.path.join(gpkg_dir, fn)

    if county in ("wales", "scotland"):
        url = f"https://download.geofabrik.de/europe/united-kingdom/{county}/{county}-latest-free.gpkg.zip"
    else:
        url = f"https://download.geofabrik.de/europe/united-kingdom/england/{county}/{county}-latest-free.gpkg.zip"

    print(f"\nDownloading Geofabrik {county} GeoPackage...")
    time.sleep(2.5)
    last_err = None
    for attempt in range(3):
        res = subprocess.run(
            ["curl", "-fsSL", "-A", UA, "-o", zip_path, url],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and os.path.exists(zip_path) and os.path.getsize(zip_path) > 10000:
            break
        last_err = (res.stderr or f"exit {res.returncode}").strip()
        wait_s = 12 * (attempt + 1)
        print(f"  [RETRY {attempt + 1}/3] Geofabrik {county}: {last_err} — waiting {wait_s}s...")
        time.sleep(wait_s)
    else:
        raise RuntimeError(f"Geofabrik download failed for {county}: {last_err}")
    os.makedirs(gpkg_dir, exist_ok=True)
    subprocess.run(["unzip", "-oq", zip_path, "-d", gpkg_dir], check=True)
    os.remove(zip_path)
    for fn in os.listdir(gpkg_dir):
        if fn.endswith(".gpkg"):
            return os.path.join(gpkg_dir, fn)
    raise RuntimeError(f"No .gpkg extracted for {county}")


def cleanup_county_gpkg(county):
    if os.environ.get("KEEP_TMP") == "1":
        return
    gpkg_dir = f"/tmp/uk-gpkg-{county}"
    if os.path.isdir(gpkg_dir):
        for fn in os.listdir(gpkg_dir):
            try:
                os.remove(os.path.join(gpkg_dir, fn))
            except OSError:
                pass
        try:
            os.rmdir(gpkg_dir)
        except OSError:
            pass


def extract_roads_for_authorities(gpkg_path, auth_specs, ons_cache, controlled_names_by_auth=None):
    """
    Single SQLite pass over a Geofabrik GPKG extracting named residential/living_street roads
    (PLUS any named highway matching an official council CPZ/paid order) clipped strictly to each
    authority's ONS polygon.
    """
    auth_geoms = {}
    for spec in auth_specs:
        g, bb = merge_ons_geoms(spec["ons"], ons_cache)
        if not g:
            print(f"  [WARN] Missing ONS boundary for {spec['id']} ({spec['ons']})")
            continue
        auth_geoms[spec["id"]] = (g, bb)

    roads_by_auth = {aid: [] for aid in auth_geoms}
    if not auth_geoms:
        return auth_geoms, roads_by_auth

    # Union of all controlled street keys across authorities in this county so we keep tertiary/secondary CPZ roads too
    all_ctrl_keys = set()
    if controlled_names_by_auth:
        for ks in controlled_names_by_auth.values():
            all_ctrl_keys.update(ks)

    conn = sqlite3.connect(gpkg_path)
    cur = conn.cursor()
    # Query named roads from Geofabrik's gis_osm_roads_free table
    sql = """
        SELECT name, fclass, geom
        FROM gis_osm_roads_free
        WHERE name IS NOT NULL AND name != ''
          AND fclass IN ('residential', 'living_street', 'unclassified', 'tertiary', 'secondary', 'primary')
    """
    for name, hwy, blob in cur.execute(sql):
        if not name or not blob:
            continue
        skey = norm_street(name)
        is_res = hwy in ("residential", "living_street")
        if not is_res and skey not in all_ctrl_keys:
            continue

        parsed = parse_gpkg_wkb(blob)
        if not parsed:
            continue
        gtype, coords = parsed
        if gtype == "LineString":
            if len(coords) < 2:
                continue
            mid = coords[len(coords) // 2]
            seg = simplify_line(coords, max_pts=8)
        elif gtype == "MultiLineString":
            if not coords:
                continue
            mid = coords[0][len(coords[0]) // 2]
            seg = simplify_line(coords[0], max_pts=8)
        else:
            continue

        lon, lat = mid[0], mid[1]
        for aid, (geom, bb) in auth_geoms.items():
            if not (bb[0] <= lat <= bb[2] and bb[1] <= lon <= bb[3]):
                continue
            if point_in_geom(lon, lat, geom):
                # For non-residential roads, only include if controlled in THIS authority
                if not is_res:
                    if not controlled_names_by_auth or skey not in controlled_names_by_auth.get(aid, set()):
                        break
                roads_by_auth[aid].append((name.strip(), seg, lon, lat))
                break

    conn.close()
    return auth_geoms, roads_by_auth


# ==============================================================================
# COUNCIL DATA LOADERS (TRAFFWEB, BRISTOL, SURREY)
# ==============================================================================

_BAD_ORDER_TYPES = (
    "disabled", "blue badge", "loading", "bus ", "taxi", "coach", "cycle", "motorcycle",
    "ambulance", "police", "doctor", "car club", "electric", "ev ", "caravan", "verge",
    "footway", "pavement", "off-street", "car park", "school", "pedestrian", "keep clear",
    "clearway", "hospital", "no waiting", "no stopping", "one way", "speed limit", "box junction",
    "hatched", "crossing",
)
_GOOD_ORDER_TYPES = (
    "permit", "resident", "pay", "shared", "limited waiting", "waiting limited",
    "cpz", "zonal", "voucher", "disc", "controlled", "parking place", "parking zone", "parking bay",
)


def _extract_zone_code(text):
    for pat in (
        r"\bZone[_\s]+([A-Z0-9]{1,5})\b",
        r"\(\s*Zone[_\s]+([A-Z0-9]{1,5})\s*\)",
        r"\bArea[_\s]+([A-Z0-9]{1,4})\b",
        r"\(([A-Z]{1,3}\d?)\)\s*$",
    ):
        m = re.search(pat, text, re.I)
        if m:
            c = m.group(1).upper()
            if c not in ("ONLY", "BAY", "MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN", "AT", "ALL"):
                return c
    return ""


def _build_wfs_filter(keywords):
    clauses = "".join(
        f'<PropertyIsLike wildCard="*" singleChar="." escape="!" matchCase="false">'
        f"<PropertyName>order_type</PropertyName><Literal>*{kw}*</Literal></PropertyIsLike>"
        for kw in keywords
    )
    return f"<Filter><Or>{clauses}</Or></Filter>"


def load_traffweb_authority(spec):
    """
    Fast 2-4 request Traffweb WFS loader for any UK authority:
      - Fetches twpzones polygons if spec.get('twpzones') is True
      - Fetches ordersr + split ordersl with OGC WFS Filter on parking order types
    Returns (street_map, cpz_polys).
    """
    slug = spec["slug"]
    prefix = spec["prefix"]
    bname = spec["name"]
    fallback = spec["fallback"]

    cpz_polys = []
    if spec.get("twpzones"):
        myz = ",".join(str(i) for i in range(1, 250))
        uz = (
            f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0"
            f"&REQUEST=GetFeature&TYPENAME=twpzones&DTO={TRAFFWEB_DTO}&MYORDERS={myz}"
        )
        try:
            xml = fetch_text(uz, timeout=35)
            for fm in re.findall(r"<gml:featureMember>(.*?)</gml:featureMember>", xml, re.S):
                g = parse_gml_polygons_osgb36(fm)
                if not g:
                    continue
                m_nm = re.search(r"<ms:polyname>(.*?)</ms:polyname>", fm, re.S)
                m_info = re.search(r"<ms:poly_info>(.*?)</ms:poly_info>", fm, re.S)
                nm = strip_tags(m_nm.group(1)) if m_nm else f"{bname} CPZ"
                info = strip_tags(m_info.group(1)) if m_info else ""
                if not info and not any(k in nm.lower() for k in ("zone", "cpz", "permit", "parking", "res")):
                    continue
                zcode = _extract_zone_code(nm) or re.sub(r"[^A-Z0-9]+", "", nm.replace("Zone", "").replace("CPZ", "").upper())[:4] or "CPZ"
                times, bh_hint = normalize_hours(info, fallback=fallback)
                cpz_polys.append({
                    "code": f"{prefix}-{zcode}",
                    "name": f"{bname} {nm.title() if nm.isupper() else nm}",
                    "times": times,
                    "bankHolidayFree": True if bh_hint is None else bh_hint,
                    "geometry": g,
                })
        except Exception as e:
            print(f"  [WARN] {slug} twpzones: {e}")

    # Query ordersr + split ordersl using 2 small OGC filters so big counties never time out
    myo = ",".join(str(i) for i in range(1000, 1150))
    f1 = urllib.parse.quote(_build_wfs_filter(["permit", "resident", "cpz", "zonal", "controlled"]))
    f2 = urllib.parse.quote(_build_wfs_filter(["pay", "shared", "limited waiting", "waiting limited", "voucher", "disc"]))

    urls = [
        ("ordersr", f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=ordersr&DTO={TRAFFWEB_DTO}&MYORDERS={myo}&PROPERTYNAME=street_name,order_type,restriction&FILTER={f1}"),
        ("ordersr", f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=ordersr&DTO={TRAFFWEB_DTO}&MYORDERS={myo}&PROPERTYNAME=street_name,order_type,restriction&FILTER={f2}"),
        ("ordersl", f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=ordersl&DTO={TRAFFWEB_DTO}&MYORDERS={myo}&PROPERTYNAME=street_name,order_type,restriction&FILTER={f1}"),
        ("ordersl", f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=ordersl&DTO={TRAFFWEB_DTO}&MYORDERS={myo}&PROPERTYNAME=street_name,order_type,restriction&FILTER={f2}"),
    ]

    def fetch_one(item):
        layer, u = item
        try:
            xml = fetch_text(u, timeout=40)
        except Exception as e:
            print(f"  [WARN] {slug} {layer}: {e}")
            return []
        rows = []
        for fm in re.findall(r"<gml:featureMember>(.*?)</gml:featureMember>", xml, re.S):
            ms = re.search(r"<ms:street_name>([^<]+)</ms:street_name>", fm)
            if not ms:
                continue
            st = unesc(ms.group(1)).strip()
            mo = re.search(r"<ms:order_type>([^<]+)</ms:order_type>", fm)
            mr = re.search(r"<ms:restriction>([^<]+)</ms:restriction>", fm)
            ot = unesc(mo.group(1)).strip() if mo else ""
            rest = unesc(mr.group(1)).strip() if mr else ""
            rows.append((layer, st, ot, rest))
        return rows

    best_by_street = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        for rows in ex.map(fetch_one, urls):
            for layer, st, ot, rest in rows:
                low_ot = ot.lower()
                if any(bad in low_ot for bad in _BAD_ORDER_TYPES) and not any(g in low_ot for g in ("permit", "resident", "pay", "shared", "limited waiting", "waiting limited")):
                    continue
                skey = norm_street(st)
                if len(skey) < 3:
                    continue

                low = (ot + " " + rest).lower()
                if layer == "ordersr":
                    prio = 4
                elif "resident" in low and "permit" in low:
                    prio = 3
                elif "permit" in low or "cpz" in low or "zonal" in low or "voucher" in low or "disc" in low:
                    prio = 2
                elif "pay" in low:
                    prio = 2
                else:
                    prio = 1

                chosen = rest or ot
                if "/" in chosen:
                    halves = [h.strip() for h in chosen.split("/") if h.strip()]
                    perm_h = [h for h in halves if "permit" in h.lower() or "resident" in h.lower()]
                    if perm_h:
                        chosen = perm_h[0]

                zcode = _extract_zone_code(chosen) or _extract_zone_code(rest) or _extract_zone_code(ot)
                has_time = bool(re.search(r"\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)|\d{2}:\d{2}", chosen, re.I))
                score = prio * 10 + (3 if zcode else 0) + (2 if has_time else 0)

                prev = best_by_street.get(skey)
                if prev and prev[0] >= score:
                    continue

                hrs, bh_hint = normalize_hours(chosen, fallback="")
                if not hrs:
                    hrs, bh_hint2 = normalize_hours(ot, fallback=fallback)
                    if bh_hint is None:
                        bh_hint = bh_hint2

                is_paid_only = ("pay" in low_ot or "payment" in low_ot) and ("permit" not in low and "resident" not in low)
                rraw = "paid-for" if is_paid_only else "cpz-controlled"
                if zcode:
                    label = f"{bname} Zone {zcode}"
                elif is_paid_only:
                    label = f"{bname} Paid Parking"
                elif "limited waiting" in low_ot or "waiting limited" in low_ot:
                    label = f"{bname} Limited Waiting"
                else:
                    label = f"{bname} Permit/CPZ"

                best_by_street[skey] = (score, {
                    "code": f"{prefix}-{zcode}" if zcode else "",
                    "name": label,
                    "hours": hrs,
                    "restrictionRaw": rraw,
                    "bankHolidayFree": True if bh_hint is None else bh_hint,
                })

    street_map = {k: v[1] for k, v in best_by_street.items()}
    return street_map, cpz_polys


def load_bristol():
    """Load official Bristol Residents' Parking Schemes (Layer 2) + Council Car Parks (Layer 5)."""
    feats = fetch_arcgis_all("https://maps2.bristol.gov.uk/server2/rest/services/ext/ll_transport/MapServer/2")
    # Fetch official hours from Bristol RPZ pages in parallel
    urls = sorted(set(str((f.get("properties") or {}).get("URL") or "").strip() for f in feats if (f.get("properties") or {}).get("URL")))
    url_hours = {}

    def scrape_bristol_page(u):
        try:
            h = fetch_text(u, timeout=12)
            txt = strip_tags(h)
            m = re.search(r"(?:operates?|hours?|in\s+force|applies)[^.]{0,120}(?:monday|mon)[^.]{0,90}(?:am|pm|00)", txt, re.I)
            if m:
                hrs, _ = normalize_hours(m.group(0), fallback="")
                if hrs:
                    return (u, hrs)
        except Exception:
            pass
        return (u, "")

    with ThreadPoolExecutor(max_workers=8) as ex:
        for u, hrs in ex.map(scrape_bristol_page, urls):
            if hrs:
                url_hours[u] = hrs

    polys = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        status = str(p.get("STATUS") or "").lower()
        if status and "force" not in status and "operation" not in status:
            continue
        code = str(p.get("CODE") or "RPZ").strip().upper()
        name = str(p.get("AREA_NAME") or f"Bristol Zone {code}").strip()
        u = str(p.get("URL") or "").strip()
        default_h = "Mon-Sat 08:00-18:00" if code == "CPZ" else "Mon-Fri 09:00-17:00"
        hrs = url_hours.get(u) or default_h
        polys.append({
            "code": f"BS-{code}",
            "name": f"Bristol {name}",
            "times": hrs,
            "bankHolidayFree": True,
            "geometry": g,
        })

    cp_spots = []
    try:
        cp_feats = fetch_arcgis_all("https://maps2.bristol.gov.uk/server2/rest/services/ext/ll_transport/MapServer/5")
        for i, f in enumerate(cp_feats):
            p = f.get("properties") or {}
            g = f.get("geometry")
            if not g:
                continue
            if g["type"] == "Point":
                lon, lat = round(g["coordinates"][0], 5), round(g["coordinates"][1], 5)
            else:
                bb = geom_bbox(g)
                if not bb:
                    continue
                lat, lon = round((bb[0] + bb[2]) / 2, 5), round((bb[1] + bb[3]) / 2, 5)
            cname = str(p.get("NAME") or p.get("CAR_PARK") or f"Bristol Car Park {i+1}").strip()
            spaces = p.get("SPACES") or p.get("TOTAL_SPACES")
            cp_spots.append({
                "id": f"bristol-cp-{i+1}",
                "source": "bristol",
                "category": "car-park",
                "name": cname,
                "subtitle": "Bristol Council Car Park",
                "lat": lat,
                "lon": lon,
                "spaces": int(spaces) if spaces and str(spaces).isdigit() else None,
                "restrictionRaw": "off-street car park",
                "timesOfOperation": "24 hours",
                "fee": "yes",
            })
            cp_spots[-1] = {k: v for k, v in cp_spots[-1].items() if v is not None}
    except Exception as e:
        print(f"  [WARN] Bristol car parks skipped: {e}")

    return polys, cp_spots


def load_surrey():
    """
    Load live 2026 Surrey County Council ArcGIS Parking Restrictions across all 10 districts.
    Returns a spatial grid index {(lat_bin, lon_bin): [info, ...]} for fast matching against
    Surrey OSM residential streets + Woking CPZ polygons.
    """
    districts = [
        ("Elmbridge", 8),
        ("Epsom_Ewell", 5),
        ("Mole_Valley", 8),
        ("Reigate_Banstead", 8),
        ("Runnymede", 10),
        ("Spelthorne", 8),
        ("Surrey_Heath", 10),
        ("Tandridge", 8),
        ("Waverley", 8),
        ("Woking", 17),
    ]
    grid = defaultdict(list)
    total_feats = 0

    def fetch_district(item):
        dname, lid = item
        url = f"https://sccmaps.surreycc.gov.uk/webmaps/rest/services/Highways_Team/Parking_Restrictions_Current_{dname}/MapServer/{lid}"
        # Pull permit, paid, shared-use, and free limited-waiting bays across Surrey
        where = (
            "R_Type LIKE '%Permit%' OR R_Type LIKE '%permit%' "
            "OR R_Type LIKE '%Paid%' OR R_Type LIKE '%paid%' "
            "OR R_Type LIKE '%Shared%' OR R_Type LIKE '%shared%' "
            "OR R_Type LIKE '%Pay%' OR R_Type LIKE '%pay%' "
            "OR R_Type LIKE '%Limited%' OR R_Type LIKE '%limited%' "
            "OR R_Type LIKE '%Free parking%' "
            "OR R_Type LIKE '%Resident%' OR R_Type LIKE '%resident%'"
        )
        try:
            feats = fetch_arcgis_all(url, where=where, out_fields="Restrictio,R_Type", timeout=45)
        except Exception as e:
            print(f"  [WARN] Surrey {dname}: {e}")
            return []
        pts = []
        pretty_d = dname.replace("_", " ")
        for f in feats:
            p = f.get("properties") or {}
            g = f.get("geometry")
            if not g:
                continue
            r_txt = str(p.get("Restrictio") or "").strip()
            r_type = str(p.get("R_Type") or "").strip()
            low = (r_txt + " " + r_type).lower()
            if any(b in low for b in ("disabled", "blue badge", "loading", "bus ", "taxi", "cycle", "motorcycle", "school", "double yellow", "at any time")):
                if not any(ok in low for ok in ("permit", "resident", "pay", "paid", "shared", "limited waiting", "free parking")):
                    continue
            # Extract representative points from EVERY sub-line (Surrey dissolves many bays per MultiLineString)
            coords = g.get("coordinates") or []
            sample_pts = []
            if g["type"] == "LineString" and coords:
                sample_pts.append(coords[len(coords) // 2])
            elif g["type"] == "MultiLineString" and coords:
                for sub in coords:
                    if sub:
                        sample_pts.append(sub[len(sub) // 2])
            elif g["type"] == "Point" and len(coords) >= 2:
                sample_pts.append(coords)
            if not sample_pts:
                continue
            hrs, bh_hint = normalize_hours(r_txt or r_type, fallback="Mon-Sat 08:30-18:30")
            is_paid = ("paid" in low or "pay" in low) and ("permit" not in low and "resident" not in low)
            prio = 3 if ("permit" in low or "resident" in low) else (2 if is_paid else 1)
            info = {
                "prio": prio,
                "code": "",
                "name": f"Surrey ({pretty_d}) {'Paid Parking' if is_paid else 'Permit/CPZ' if prio == 3 else 'Limited Waiting'}",
                "hours": hrs,
                "restrictionRaw": "paid-for" if is_paid else "cpz-controlled",
                "bankHolidayFree": True if bh_hint is None else bh_hint,
            }
            for pt in sample_pts:
                pts.append((pt[0], pt[1], info))
        return pts

    with ThreadPoolExecutor(max_workers=5) as ex:
        for pts in ex.map(fetch_district, districts):
            total_feats += len(pts)
            for lon, lat, info in pts:
                bx, by = int(math.floor(lon / 0.0005)), int(math.floor(lat / 0.00035))
                grid[(bx, by)].append((lon, lat, info))

    print(f"  Surrey ArcGIS: loaded {total_feats} permit/paid/limited restrictions across 10 districts.")
    return grid


# ==============================================================================
# STREET BUILDER, SPATIAL TILING & INDEX UPSERT
# ==============================================================================

def build_spots_for_authority(spec, roads, street_map=None, cpz_polys=None, surrey_grid=None, extra_spots=None):
    bid = spec["id"]
    bname = spec["name"]
    street_map = street_map or {}
    cpz_polys = cpz_polys or []

    poly_index = []
    for p in cpz_polys:
        bb = geom_bbox(p["geometry"])
        if bb:
            poly_index.append((p, bb))

    # Group by (street_name, ~2.5km town cell) so "Station Road" in different towns stays distinct
    grouped = defaultdict(list)
    for name, seg, lon, lat in roads:
        grouped[(name, round(lat * 40), round(lon * 25))].append((seg, lon, lat))

    spots = []
    idx = 0
    for (st_name, _, _), segs in grouped.items():
        idx += 1
        all_coords = [s[0] for s in segs]
        mid_seg = segs[len(segs) // 2]
        lon, lat = mid_seg[1], mid_seg[2]

        skey = norm_street(st_name)
        matched = None

        # 1. Check official CPZ polygons first (highest fidelity)
        if poly_index:
            for p, bb in poly_index:
                if bb[0] <= lat <= bb[2] and bb[1] <= lon <= bb[3]:
                    if point_in_geom(lon, lat, p["geometry"]):
                        matched = {
                            "code": p["code"],
                            "name": p["name"],
                            "hours": p["times"],
                            "restrictionRaw": "cpz-controlled",
                            "bankHolidayFree": p.get("bankHolidayFree", True),
                        }
                        break

        # 2. Check official street-name map (Traffweb)
        if not matched and skey in street_map:
            matched = street_map[skey]

        # 3. Check Surrey spatial restriction grid (~45m radius across every segment of this street)
        if not matched and surrey_grid:
            best = None
            for _, slon, slat in segs:
                bx, by = int(math.floor(slon / 0.0005)), int(math.floor(slat / 0.00035))
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for rlon, rlat, info in surrey_grid.get((bx + dx, by + dy), ()):
                            if abs(rlat - slat) < 0.0004 and abs(rlon - slon) < 0.0006:
                                if not best or info["prio"] > best["prio"]:
                                    best = info
            if best:
                matched = best

        if matched:
            line_geom = (
                {"type": "LineString", "coordinates": all_coords[0]}
                if len(all_coords) == 1
                else {"type": "MultiLineString", "coordinates": all_coords[:6]}
            )
            sp = {
                "id": f"{bid}-{idx}",
                "source": bid,
                "category": "street-zone",
                "name": st_name,
                "subtitle": f"{matched['name']} · {bname}",
                "lat": lat,
                "lon": lon,
                "lineGeometry": line_geom,
                "restrictionRaw": matched.get("restrictionRaw", "cpz-controlled"),
                "timesOfOperation": matched["hours"],
                "bankHolidayFree": matched.get("bankHolidayFree", True),
            }
            if matched.get("code"):
                sp["cpz"] = matched["code"]
            spots.append(sp)
        else:
            compact_coords = [simplify_line(c, max_pts=6) for c in all_coords[:4]]
            line_geom = (
                {"type": "LineString", "coordinates": compact_coords[0]}
                if len(compact_coords) == 1
                else {"type": "MultiLineString", "coordinates": compact_coords}
            )
            spots.append({
                "id": f"{bid}-{idx}",
                "source": bid,
                "category": "street-zone",
                "name": st_name,
                "subtitle": f"Uncontrolled Street · {bname}",
                "lat": lat,
                "lon": lon,
                "lineGeometry": line_geom,
                "restrictionRaw": "free-uncontrolled-street",
                "timesOfOperation": "",
            })

    if extra_spots:
        spots.extend(extra_spots)

    # Simplify CPZ polygons for compact overlay rendering
    cpz_zones_out = []
    for i, p in enumerate(cpz_polys):
        cpz_zones_out.append({
            "id": f"{bid}-cpz-{i+1}",
            "code": p["code"],
            "name": p["name"],
            "weekdayHours": p["times"],
            "saturdayHours": p["times"],
            "timesOfOperation": p["times"],
            "geometry": simplify_poly(p["geometry"], step=3, max_pts=65),
        })

    return spots, cpz_zones_out


def split_spots_spatially(spots, max_per_tile=MAX_TILE_SPOTS):
    """Recursively split a large county's spots along its longest axis into balanced spatial tiles."""
    if len(spots) <= max_per_tile:
        return [spots]
    lats = [s["lat"] for s in spots]
    lons = [s["lon"] for s in spots]
    lat_span = max(lats) - min(lats)
    lon_span = (max(lons) - min(lons)) * math.cos(math.radians((min(lats) + max(lats)) / 2))
    key = "lat" if lat_span >= lon_span else "lon"
    ordered = sorted(spots, key=lambda s: s[key])
    mid = len(ordered) // 2
    return split_spots_spatially(ordered[:mid], max_per_tile) + split_spots_spatially(ordered[mid:], max_per_tile)


def write_authority_tiles(spec, spots, cpz_zones):
    bid = spec["id"]
    bname = spec["name"]
    tiles = split_spots_spatially(spots, MAX_TILE_SPOTS)

    # Remove stale old tiles for this authority if tile count changed
    for fn in os.listdir(OUT_DIR):
        if fn == f"{bid}.json" or (fn.startswith(f"{bid}-") and fn.endswith(".json") and fn[len(bid) + 1 : -5].isdigit()):
            try:
                os.remove(os.path.join(OUT_DIR, fn))
            except OSError:
                pass

    metas = []
    tot_kb = 0.0
    free_c = sum(1 for s in spots if s.get("restrictionRaw") == "free-uncontrolled-street")
    cpz_c = sum(1 for s in spots if s.get("restrictionRaw") == "cpz-controlled")
    paid_c = sum(1 for s in spots if s.get("restrictionRaw") == "paid-for")
    cp_c = sum(1 for s in spots if s.get("category") == "car-park")

    for ti, tile_spots in enumerate(tiles):
        tid = bid if len(tiles) == 1 else f"{bid}-{ti + 1}"
        fname = f"{tid}.json"
        fpath = os.path.join(OUT_DIR, fname)

        lats = [s["lat"] for s in tile_spots]
        lons = [s["lon"] for s in tile_spots]
        tbbox = [round(min(lats) - 0.002, 5), round(min(lons) - 0.002, 5), round(max(lats) + 0.002, 5), round(max(lons) + 0.002, 5)]

        # Attach CPZ polygons whose bbox overlaps this tile
        tile_cpzs = []
        for z in cpz_zones:
            zb = geom_bbox(z["geometry"])
            if zb and not (tbbox[3] < zb[1] or tbbox[1] > zb[3] or tbbox[2] < zb[0] or tbbox[0] > zb[2]):
                tile_cpzs.append(z)

        payload = {
            "id": tid,
            "name": bname,
            "spots": tile_spots,
        }
        if tile_cpzs:
            payload["cpzZones"] = tile_cpzs

        with open(fpath, "w") as f:
            json.dump(payload, f, separators=(",", ":"))
        kb = os.path.getsize(fpath) / 1024
        tot_kb += kb

        metas.append({
            "id": tid,
            "name": bname,
            "file": f"./data/areas/{fname}",
            "bbox": tbbox,
            "streetCount": len(tile_spots),
            "cpzCount": len(tile_cpzs),
            "coverage": "street-cpz",
        })

    print(
        f"[BUILT] {bname:32s} | {len(spots):5d} spots "
        f"({free_c:5d} free, {cpz_c:4d} CPZ, {paid_c:3d} paid, {cp_c:2d} cp) "
        f"| {len(tiles):2d} tiles | {len(cpz_zones):2d} polys | {tot_kb:7.1f} KB"
    )
    return metas


def upsert_index(new_metas, replaced_base_ids):
    with open(INDEX_PATH, "r") as f:
        data = json.load(f)
    kept = []
    for a in data.get("areas", []):
        base = re.sub(r"-\d+$", "", a["id"])
        if base in replaced_base_ids:
            continue
        kept.append(a)
    kept.extend(new_metas)
    kept.sort(key=lambda x: (x["name"], x["id"]))
    with open(INDEX_PATH, "w") as f:
        json.dump({"generatedAt": "2026-12-28", "areas": kept}, f, indent=2)
    unique_auths = len(set(a["name"] for a in kept))
    tot_streets = sum(a["streetCount"] for a in kept)
    tot_polys = sum(a["cpzCount"] for a in kept)
    print(f"  -> Index updated: {unique_auths} UK authorities ({len(kept)} chunks) | {tot_streets:,} streets/bays | {tot_polys:,} CPZ polygons.")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    only_env = os.environ.get("ONLY", "").strip()
    skip_existing = os.environ.get("SKIP_EXISTING") == "1"

    existing_bases = set()
    if skip_existing and os.path.exists(INDEX_PATH):
        idx = json.load(open(INDEX_PATH))
        for a in idx.get("areas", []):
            existing_bases.add(re.sub(r"-\d+$", "", a["id"]))

    if only_env:
        wanted = set(x.strip() for x in only_env.split(",") if x.strip())
        selected = [s for s in UK_AUTHORITIES if s["id"] in wanted]
    else:
        selected = [s for s in UK_AUTHORITIES if s["id"] not in existing_bases]

    if not selected:
        print("Nothing to build (all selected authorities already exist).")
        return

    needed_ons = sorted(set(nm for s in selected for nm in s["ons"]))
    ons_cache = load_ons_boundaries(needed_ons)

    # Group selected authorities by Geofabrik county GPKG so each county is downloaded ONCE
    by_gpkg = defaultdict(list)
    for spec in selected:
        by_gpkg[spec["gpkg"]].append(spec)

    print(f"Building {len(selected)} UK authorities across {len(by_gpkg)} Geofabrik GeoPackages...")

    for county, specs in by_gpkg.items():
        # Step A: Fetch official council parking rules FIRST (so we know controlled non-residential road names too!)
        council_data = {}
        ctrl_names_by_auth = {}
        for spec in specs:
            aid = spec["id"]
            try:
                if spec["kind"] == "traffweb":
                    sm, polys = load_traffweb_authority(spec)
                    council_data[aid] = ("traffweb", sm, polys, None, None)
                    ctrl_names_by_auth[aid] = set(sm.keys())
                    print(f"  Fetched {spec['name']} Traffweb: {len(sm)} controlled streets, {len(polys)} CPZ polys.")
                elif spec["kind"] == "bristol":
                    polys, cp_spots = load_bristol()
                    council_data[aid] = ("bristol", {}, polys, None, cp_spots)
                    ctrl_names_by_auth[aid] = set()
                    print(f"  Fetched Bristol ArcGIS: {len(polys)} RPZ polys, {len(cp_spots)} car parks.")
                elif spec["kind"] == "surrey":
                    grid = load_surrey()
                    council_data[aid] = ("surrey", {}, [], grid, None)
                    ctrl_names_by_auth[aid] = set()
            except Exception as e:
                print(f"  [ERR] Failed fetching council data for {spec['name']}: {e}", file=sys.stderr)

        valid_specs = []
        for s in specs:
            cd = council_data.get(s["id"])
            if not cd:
                continue
            _, sm, polys, sgrid, _ = cd
            if len(sm) >= 10 or len(polys) > 0 or (sgrid and len(sgrid) > 0):
                valid_specs.append(s)
        if not valid_specs:
            continue

        # Step B: Download this county's GPKG, extract roads strictly clipped to ONS boundaries, then delete GPKG
        try:
            gpkg_path = download_county_gpkg(county)
            auth_geoms, roads_by_auth = extract_roads_for_authorities(
                gpkg_path, valid_specs, ons_cache, ctrl_names_by_auth
            )
        except Exception as e:
            print(f"  [ERR] Failed GPKG extraction for {county}: {e}", file=sys.stderr)
            cleanup_county_gpkg(county)
            continue
        finally:
            cleanup_county_gpkg(county)

        # Step C: Build spots & spatial tiles and upsert index immediately (resumable!)
        county_metas = []
        replaced = set()
        for spec in valid_specs:
            aid = spec["id"]
            roads = roads_by_auth.get(aid) or []
            if not roads:
                print(f"  [WARN] 0 OSM roads extracted for {spec['name']} — skipping.")
                continue
            _, sm, polys, sgrid, extra_cp = council_data[aid]
            spots, cpz_out = build_spots_for_authority(
                spec, roads, street_map=sm, cpz_polys=polys, surrey_grid=sgrid, extra_spots=extra_cp
            )
            ctrl_total = sum(1 for s in spots if s.get("restrictionRaw") in ("cpz-controlled", "paid-for"))
            if ctrl_total < 10:
                print(f"  [WARN] {spec['name']} matched only {ctrl_total} controlled streets — skipping to avoid inaccurate free labels.")
                continue
            metas = write_authority_tiles(spec, spots, cpz_out)
            county_metas.extend(metas)
            replaced.add(aid)

        if county_metas:
            upsert_index(county_metas, replaced)


if __name__ == "__main__":
    main()
