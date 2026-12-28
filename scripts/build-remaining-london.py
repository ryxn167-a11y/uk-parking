#!/usr/bin/env python3
"""
Builds official street-by-street parking chunks for the remaining 15 Greater London
local authorities, bringing coverage to ALL 33/33 (32 boroughs + City of London):

  Group A (official CPZ polygon APIs):
    - brent, hackney, southwark, redbridge, hillingdon, sutton, enfield, bexley
  Group B (official Traffweb WFS street-level traffic orders):
    - lewisham, waltham-forest, greenwich, havering, croydon
  Group C (official council street / coordinate lookup APIs, cached locally):
    - wandsworth, bromley

Optional env vars:
  ONLY=southwark,hackney   Rebuild only listed borough IDs
  KEEP_TMP=1               Keep /tmp/greater-london.gpkg after completion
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
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

OUT_DIR = "public/data/areas"
INDEX_PATH = f"{OUT_DIR}/index.json"
GPKG_ZIP = "/tmp/london.gpkg.zip"
GPKG_FILE = "/tmp/greater-london.gpkg"
WANDSWORTH_CACHE = "scripts/.wandsworth-cpz-cache.json"
BROMLEY_CACHE = "scripts/.bromley-cpz-cache.json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"
TRAFFWEB_DTO = "2026-12-28"

TARGET_BOROUGHS = {
    "bexley": "Bexley",
    "brent": "Brent",
    "bromley": "Bromley",
    "croydon": "Croydon",
    "enfield": "Enfield",
    "greenwich": "Greenwich",
    "hackney": "Hackney",
    "havering": "Havering",
    "hillingdon": "Hillingdon",
    "lewisham": "Lewisham",
    "redbridge": "Redbridge",
    "southwark": "Southwark",
    "sutton": "Sutton",
    "waltham-forest": "Waltham Forest",
    "wandsworth": "Wandsworth",
}


# ==============================================================================
# HTTP / IO HELPERS
# ==============================================================================

def fetch_bytes(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_text(url, timeout=25):
    return fetch_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def fetch_json(url, timeout=25):
    raw = fetch_text(url, timeout=timeout).strip()
    if raw.startswith("/*") and raw.endswith("*/"):
        raw = raw[2:-2].strip()
    return json.loads(raw)


def fetch_arcgis_all(layer_url):
    features = []
    offset = 0
    while True:
        u = (
            f"{layer_url}/query?where=1%3D1&outFields=*&outSR=4326"
            f"&f=geojson&resultOffset={offset}&resultRecordCount=1000"
        )
        data = fetch_json(u, timeout=30)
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
# OSGB36 (EPSG:27700) <-> WGS84 (EPSG:4326) (Airy 1830 / GRS80 Helmert)
# ==============================================================================

_AIRY_A, _AIRY_B = 6377563.396, 6356256.909
_WGS_A, _WGS_B = 6378137.0, 6356752.3141
_F0 = 0.9996012717
_LAT0 = math.radians(49.0)
_LON0 = math.radians(-2.0)
_N0, _E0 = -100000.0, 400000.0

# OSGB36 -> WGS84 Helmert parameters (tx, ty, tz in m; rx, ry, rz in arcsec; s in ppm)
_TX, _TY, _TZ = 446.448, -125.157, 542.060
_RX = math.radians(0.1502 / 3600.0)
_RY = math.radians(0.2470 / 3600.0)
_RZ = math.radians(0.8421 / 3600.0)
_S = -20.4894e-6


def _helmert(x, y, z, tx, ty, tz, rx, ry, rz, s):
    x2 = tx + (1 + s) * x - rz * y + ry * z
    y2 = ty + rz * x + (1 + s) * y - rx * z
    z2 = tz - ry * x + rx * y + (1 + s) * z
    return x2, y2, z2


def _ll_to_cart(lat, lon, a, b):
    e2 = 1.0 - (b * b) / (a * a)
    sin_lat, cos_lat = math.sin(lat), math.cos(lat)
    nu = a / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
    x = nu * cos_lat * math.cos(lon)
    y = nu * cos_lat * math.sin(lon)
    z = (1.0 - e2) * nu * sin_lat
    return x, y, z


def _cart_to_ll(x, y, z, a, b):
    e2 = 1.0 - (b * b) / (a * a)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - e2))
    for _ in range(8):
        sin_lat = math.sin(lat)
        nu = a / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
        lat = math.atan2(z + e2 * nu * sin_lat, p)
    lon = math.atan2(y, x)
    return lat, lon


def _meridian_arc(lat, b, n):
    dlat = lat - _LAT0
    slat = lat + _LAT0
    m = (
        (1.0 + n + 1.25 * n * n + 1.25 * n * n * n) * dlat
        - (3.0 * n + 3.0 * n * n + 2.625 * n * n * n) * math.sin(dlat) * math.cos(slat)
        + (1.875 * n * n + 1.875 * n * n * n) * math.sin(2.0 * dlat) * math.cos(2.0 * slat)
        - (35.0 / 24.0) * n * n * n * math.sin(3.0 * dlat) * math.cos(3.0 * slat)
    )
    return b * _F0 * m


def osgb36_to_wgs84(E, N):
    a, b = _AIRY_A, _AIRY_B
    e2 = 1.0 - (b * b) / (a * a)
    n = (a - b) / (a + b)
    lat = _LAT0
    M = 0.0
    for _ in range(10):
        lat = (N - _N0 - M) / (a * _F0) + lat
        M = _meridian_arc(lat, b, n)
        if abs(N - _N0 - M) < 1e-5:
            break

    sin_l, cos_l, tan_l = math.sin(lat), math.cos(lat), math.tan(lat)
    nu = a * _F0 / math.sqrt(1.0 - e2 * sin_l * sin_l)
    rho = a * _F0 * (1.0 - e2) / ((1.0 - e2 * sin_l * sin_l) ** 1.5)
    eta2 = nu / rho - 1.0
    sec_l = 1.0 / cos_l
    dE = E - _E0

    VII = tan_l / (2.0 * rho * nu)
    VIII = tan_l / (24.0 * rho * (nu ** 3)) * (5.0 + 3.0 * tan_l ** 2 + eta2 - 9.0 * tan_l ** 2 * eta2)
    IX = tan_l / (720.0 * rho * (nu ** 5)) * (61.0 + 90.0 * tan_l ** 2 + 45.0 * tan_l ** 4)
    X = sec_l / nu
    XI = sec_l / (6.0 * (nu ** 3)) * (nu / rho + 2.0 * tan_l ** 2)
    XII = sec_l / (120.0 * (nu ** 5)) * (5.0 + 28.0 * tan_l ** 2 + 24.0 * tan_l ** 4)
    XIIA = sec_l / (5040.0 * (nu ** 7)) * (61.0 + 662.0 * tan_l ** 2 + 1320.0 * tan_l ** 4 + 720.0 * tan_l ** 6)

    lat_os = lat - VII * dE ** 2 + VIII * dE ** 4 - IX * dE ** 6
    lon_os = _LON0 + X * dE - XI * dE ** 3 + XII * dE ** 5 - XIIA * dE ** 7

    x, y, z = _ll_to_cart(lat_os, lon_os, _AIRY_A, _AIRY_B)
    x2, y2, z2 = _helmert(x, y, z, _TX, _TY, _TZ, _RX, _RY, _RZ, _S)
    lat_w, lon_w = _cart_to_ll(x2, y2, z2, _WGS_A, _WGS_B)
    return math.degrees(lon_w), math.degrees(lat_w)


def wgs84_to_osgb36(lon, lat):
    x, y, z = _ll_to_cart(math.radians(lat), math.radians(lon), _WGS_A, _WGS_B)
    x2, y2, z2 = _helmert(x, y, z, -_TX, -_TY, -_TZ, -_RX, -_RY, -_RZ, -_S)
    lat_os, lon_os = _cart_to_ll(x2, y2, z2, _AIRY_A, _AIRY_B)

    a, b = _AIRY_A, _AIRY_B
    e2 = 1.0 - (b * b) / (a * a)
    n = (a - b) / (a + b)
    sin_l, cos_l, tan_l = math.sin(lat_os), math.cos(lat_os), math.tan(lat_os)
    nu = a * _F0 / math.sqrt(1.0 - e2 * sin_l * sin_l)
    rho = a * _F0 * (1.0 - e2) / ((1.0 - e2 * sin_l * sin_l) ** 1.5)
    eta2 = nu / rho - 1.0
    M = _meridian_arc(lat_os, b, n)
    dL = lon_os - _LON0

    I = M + _N0
    II = (nu / 2.0) * sin_l * cos_l
    III = (nu / 24.0) * sin_l * (cos_l ** 3) * (5.0 - tan_l ** 2 + 9.0 * eta2)
    IIIA = (nu / 720.0) * sin_l * (cos_l ** 5) * (61.0 - 58.0 * tan_l ** 2 + tan_l ** 4)
    IV = nu * cos_l
    V = (nu / 6.0) * (cos_l ** 3) * (nu / rho - tan_l ** 2)
    VI = (nu / 120.0) * (cos_l ** 5) * (5.0 - 18.0 * tan_l ** 2 + tan_l ** 4 + 14.0 * eta2 - 58.0 * tan_l ** 2 * eta2)

    N = I + II * dL ** 2 + III * dL ** 4 + IIIA * dL ** 6
    E = _E0 + IV * dL + V * dL ** 3 + VI * dL ** 5
    return E, N


def _verify_projection():
    e, n = wgs84_to_osgb36(0.0155, 51.4045)
    assert abs(e - 540300) < 300 and abs(n - 169100) < 300, f"Unexpected OSGB36: {e}, {n}"
    lon2, lat2 = osgb36_to_wgs84(e, n)
    assert abs(lon2 - 0.0155) < 0.0001 and abs(lat2 - 51.4045) < 0.0001, f"Roundtrip err: {lon2}, {lat2}"


_verify_projection()


# ==============================================================================
# GEOMETRY HELPERS
# ==============================================================================

def parse_gpkg_geom(blob):
    if not blob or len(blob) < 16 or blob[:2] != b"GP":
        return None
    flags = blob[3]
    env_type = (flags >> 1) & 0x07
    offset = 8 + {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}.get(env_type, 0)

    def read_wkb(pos):
        if pos + 5 > len(blob):
            return None, pos
        endian = "<" if blob[pos] == 1 else ">"
        gtype = struct.unpack(endian + "I", blob[pos + 1 : pos + 5])[0] & 0xFF
        pos += 5
        if gtype == 2:
            npts = struct.unpack(endian + "I", blob[pos : pos + 4])[0]
            pos += 4
            pts = []
            for _ in range(npts):
                x, y = struct.unpack(endian + "dd", blob[pos : pos + 16])
                pos += 16
                pts.append([round(x, 5), round(y, 5)])
            return {"type": "LineString", "coordinates": pts}, pos
        if gtype == 3:
            nrings = struct.unpack(endian + "I", blob[pos : pos + 4])[0]
            pos += 4
            rings = []
            for _ in range(nrings):
                npts = struct.unpack(endian + "I", blob[pos : pos + 4])[0]
                pos += 4
                ring = []
                for _ in range(npts):
                    x, y = struct.unpack(endian + "dd", blob[pos : pos + 16])
                    pos += 16
                    ring.append([round(x, 5), round(y, 5)])
                rings.append(ring)
            return {"type": "Polygon", "coordinates": rings}, pos
        if gtype == 6:
            npolys = struct.unpack(endian + "I", blob[pos : pos + 4])[0]
            pos += 4
            polys = []
            for _ in range(npolys):
                sub, pos = read_wkb(pos)
                if sub and sub["type"] == "Polygon":
                    polys.append(sub["coordinates"])
            return {"type": "MultiPolygon", "coordinates": polys}, pos
        return None, pos

    geom, _ = read_wkb(offset)
    return geom


def geom_bbox(geom):
    minx, miny, maxx, maxy = 999.0, 999.0, -999.0, -999.0
    t = geom.get("type")
    if t == "Polygon":
        rings = geom["coordinates"]
    elif t == "MultiPolygon":
        rings = [r for poly in geom["coordinates"] for r in poly]
    elif t == "LineString":
        rings = [geom["coordinates"]]
    elif t == "MultiLineString":
        rings = geom["coordinates"]
    else:
        return None
    for ring in rings:
        for pt in ring:
            x, y = pt[0], pt[1]
            if x < minx: minx = x
            if x > maxx: maxx = x
            if y < miny: miny = y
            if y > maxy: maxy = y
    if minx > maxx:
        return None
    return (miny, minx, maxy, maxx)


def point_in_ring(lon, lat, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        xi, yi = ring[i][0], ring[i][1]
        xj, yj = ring[j][0], ring[j][1]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def point_in_geom(lon, lat, geom, bbox=None):
    if bbox:
        s, w, n, e = bbox
        if lat < s or lat > n or lon < w or lon > e:
            return False
    t = geom.get("type")
    if t == "Polygon":
        coords = geom["coordinates"]
        if not coords or not point_in_ring(lon, lat, coords[0]):
            return False
        for hole in coords[1:]:
            if point_in_ring(lon, lat, hole):
                return False
        return True
    if t == "MultiPolygon":
        for poly in geom["coordinates"]:
            if poly and point_in_ring(lon, lat, poly[0]):
                if not any(point_in_ring(lon, lat, hole) for hole in poly[1:]):
                    return True
    return False


def simplify_line(coords):
    if len(coords) <= 4:
        return [[round(c[0], 5), round(c[1], 5)] for c in coords]
    out = []
    for i, c in enumerate(coords):
        if i == 0 or i == len(coords) - 1 or i % 2 == 0:
            out.append([round(c[0], 5), round(c[1], 5)])
    return out


def simplify_poly(geom, step=3, max_pts=90):
    def simp_ring(ring):
        if len(ring) <= 12:
            out = [[round(p[0], 5), round(p[1], 5)] for p in ring]
        else:
            eff_step = max(step, math.ceil(len(ring) / max_pts))
            out = [[round(ring[i][0], 5), round(ring[i][1], 5)] for i in range(0, len(ring) - 1, eff_step)]
        if out and out[0] != out[-1]:
            out.append(out[0])
        return out if len(out) >= 4 else [[round(p[0], 5), round(p[1], 5)] for p in ring]

    t = geom.get("type")
    if t == "Polygon":
        return {"type": "Polygon", "coordinates": [simp_ring(r) for r in geom["coordinates"] if len(r) >= 4]}
    if t == "MultiPolygon":
        polys = []
        for poly in geom["coordinates"]:
            rings = [simp_ring(r) for r in poly if len(r) >= 4]
            if rings:
                polys.append(rings)
        return {"type": "MultiPolygon", "coordinates": polys}
    return geom


def parse_gml_polygons_osgb36(fm_xml):
    """Parse GML 3.1.1 Polygon/MultiPolygon posList coordinates in EPSG:27700 -> WGS84 GeoJSON."""
    def poslist_to_ring(pl_text):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", pl_text)]
        if len(nums) < 6:
            return None
        ring = []
        for i in range(0, len(nums) - 1, 2):
            a, b = nums[i], nums[i + 1]
            # Verify E vs N axis order (London E ~ 500k-565k, N ~ 150k-210k)
            if 120000 <= a <= 230000 and 460000 <= b <= 590000:
                E, N = b, a
            else:
                E, N = a, b
            lon, lat = osgb36_to_wgs84(E, N)
            ring.append([round(lon, 5), round(lat, 5)])
        if len(ring) >= 3 and ring[0] != ring[-1]:
            ring.append(ring[0])
        return ring if len(ring) >= 4 else None

    polys = []
    poly_blocks = re.findall(r"<gml:Polygon\b[^>]*>(.*?)</gml:Polygon>", fm_xml, re.S)
    if not poly_blocks:
        # Fallback: direct posList tags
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
# CANONICAL UK SCHEDULE NORMALIZER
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
        if 0 <= hh <= 24 and 0 <= mm <= 59:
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


def normalize_hours(raw, fallback="Mon-Fri 08:30-18:30", default_days="Mon-Sat"):
    """Return (canonical_hours, bh_free_hint) guaranteed to parse cleanly in timeParser.ts."""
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
        # Only return 24/7 if it doesn't have a specific daytime bay schedule after slash
        if not re.search(r"\d{1,2}(?::\d{2})?\s*(?:am|pm)\s*(?:-|to)\s*\d", s, re.I):
            return "Mon-Sun 00:00-24:00", bh_hint

    # Pre-clean day underscores/abbreviations & council formatting quirks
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

    # Strip statutory/zone/tariff noise
    s = re.sub(r"\bexcl\.?\s*bank\s*hol(?:iday)?s?\b", " ", s, flags=re.I)
    s = re.sub(r"\bnot\s+xmas.*?(?=\d{1,2}[:.]?\d{0,2}\s*(?:am|pm)|$)", " ", s, flags=re.I)
    s = re.sub(r"\b(?:except|excluding|not being)\b.*$", " ", s, flags=re.I)
    s = re.sub(r"\b(?:max(?:imum)?\s*stay|no\s*return)\b[^;/]*", " ", s, flags=re.I)
    s = re.sub(r"\(\s*tariff[^)]*\)|\(\s*zone[^)]*\)|\bzone[_\s]+[a-z0-9-]+\b", " ", s, flags=re.I)
    s = re.sub(r"\bp\s*and\s*d\d*\b|\btariff[_\s]+[a-z0-9]+\b", " ", s, flags=re.I)
    s = re.sub(r"\b(?:permit\s*holders?(?:\s*only)?|resident(?:s|'s)?|business(?:es)?|payment\s*parking|pay\s*(?:&|and)\s*display|limited\s*waiting|free\s*parking|cpz\s*parking\s*places?|parking\s*places?)\b", " ", s, flags=re.I)
    s = re.sub(r"\b(?:display\s*times?:|inclusive|operating|hours?|between|from|on|event\s*days?.*$)\b", " ", s, flags=re.I)

    # Convert 4-digit military times "0800 - 1830" -> "08:00-18:30"
    s = re.sub(r"\b([01]\d|2[0-4])([0-5]\d)\b", r"\1:\2", s)
    # Convert "8.30am" / "10.30-11.30 am" / "6.30 pm" -> "8:30am" / "10:30-11:30 am" / "6:30 pm"
    s = re.sub(r"\b(\d{1,2})\.([0-5]\d)\b", r"\1:\2", s)
    s = re.sub(r"(\d{1,2}(?::\d{2})?)\s+(am|pm)\b", r"\1\2", s, flags=re.I)
    s = re.sub(r"\b12\s*noon\b|\bmidday\b", "noon", s, flags=re.I)
    # Convert shared meridian ranges: "10 - 11am" -> "10am-11am", "2 - 3pm" -> "2pm-3pm"
    s = re.sub(r"\b(\d{1,2}(?::\d{2})?)\s*(?:-|to)\s*(\d{1,2}(?::\d{2})?)(am|pm)\b", r"\1\3-\2\3", s, flags=re.I)
    # Fix case where first was actually morning crossing noon e.g. "10 - 2pm" -> "10am-2pm"
    def _fix_cross_noon(m):
        a_h = int(m.group(1).split(":")[0])
        ap1 = m.group(2).lower()
        b_h = int(m.group(3).split(":")[0])
        ap2 = m.group(4).lower()
        if ap1 == "pm" and ap2 == "pm" and a_h > b_h and a_h < 12:
            return f"{m.group(1)}am-{m.group(3)}pm"
        return m.group(0)
    s = re.sub(r"\b(\d{1,2}(?::\d{2})?)(am|pm)-(\d{1,2}(?::\d{2})?)(am|pm)\b", _fix_cross_noon, s, flags=re.I)
    # Convert "12:00noon" etc.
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

    # Handle Southwark's parallel lists: days="Mon - Fri, Sat", times="08:00-18:30, 09:30-12:30"
    if "|" in s:
        d_raw, t_raw = [x.strip() for x in s.split("|", 1)]
        d_parts = [p.strip() for p in d_raw.split(",") if p.strip()]
        t_parts = [p.strip() for p in t_raw.split(",") if p.strip()]
        if len(d_parts) == len(t_parts) and len(d_parts) >= 1:
            clauses = []
            for dp, tp in zip(d_parts, t_parts):
                dl = _norm_day_spec(dp)
                prs = []
                for tm in _TIME_RANGE_RE.finditer(tp):
                    a, b = _to_24h(tm.group(1), False), _to_24h(tm.group(2), True)
                    if _valid_range(a, b):
                        prs.append(f"{a}-{b}")
                if dl and prs:
                    clauses.append(f"{dl} {', '.join(prs)}")
            if clauses:
                return "; ".join(clauses), bh_hint
        s = f"{d_raw} {t_raw}"

    # Extract tokens (day specs & time ranges) in order
    tokens = []
    for m in _DAY_SPEC_RE.finditer(s):
        tokens.append((m.start(), m.end(), "D", _norm_day_spec(m.group(0))))
    for m in _TIME_RANGE_RE.finditer(s):
        a = _to_24h(m.group(1), False)
        b = _to_24h(m.group(2), True)
        if _valid_range(a, b):
            tokens.append((m.start(), m.end(), "T", f"{a}-{b}"))
    tokens.sort(key=lambda x: x[0])

    if not tokens:
        return fallback, bh_hint

    # Decide whether format is predominantly "<Days> <Times>" or "<Times> <Days>"
    has_days = any(t[2] == "D" for t in tokens)
    has_times = any(t[2] == "T" for t in tokens)
    if not has_times:
        return fallback, bh_hint
    if not has_days:
        ts = [t[3] for t in tokens if t[2] == "T"]
        return f"{default_days} {', '.join(ts)}", bh_hint

    clauses = []
    if tokens[0][2] == "T":
        # Reversed: "<T1> [T2] <D1> ..."
        pending_t = []
        for _, _, kind, val in tokens:
            if kind == "T":
                pending_t.append(val)
            elif kind == "D":
                if pending_t:
                    clauses.append(f"{val} {', '.join(pending_t)}")
                    pending_t = []
                elif clauses:
                    # trailing day without preceding time -> ignore
                    pass
    else:
        # Normal: "<D1> <T1> [T2] <D2> <T3>..."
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
        # Deduplicate preserving order
        uniq = list(dict.fromkeys(clauses))
        return "; ".join(uniq), bh_hint
    return fallback, bh_hint


# ==============================================================================
# GEOFABRIK LOADER
# ==============================================================================

def ensure_gpkg():
    if not os.path.exists(GPKG_FILE):
        print("Downloading Geofabrik Greater London GeoPackage...")
        subprocess.run(
            [
                "curl", "-sL",
                "https://download.geofabrik.de/europe/united-kingdom/england/greater-london/greater-london-latest-free.gpkg.zip",
                "-o", GPKG_ZIP,
            ],
            check=True,
        )
        subprocess.run(["unzip", "-o", GPKG_ZIP, "greater-london.gpkg", "-d", "/tmp"], check=True, stdout=subprocess.DEVNULL)
        os.remove(GPKG_ZIP)


def load_target_borough_roads(selected_ids):
    ensure_gpkg()
    conn = sqlite3.connect(GPKG_FILE)
    cur = conn.cursor()

    wanted_names = {TARGET_BOROUGHS[bid]: bid for bid in selected_ids}
    admin_rows = cur.execute(
        "SELECT name, geom FROM gis_osm_adminareas_a_free WHERE name IS NOT NULL"
    ).fetchall()

    borough_polys = {}
    for name, blob in admin_rows:
        key = name.replace("London Borough of ", "").replace("Royal Borough of ", "").strip()
        if key not in wanted_names:
            continue
        bid = wanted_names[key]
        g = parse_gpkg_geom(blob)
        if not g or g["type"] not in ("Polygon", "MultiPolygon"):
            continue
        bb = geom_bbox(g)
        if not bb:
            continue
        area = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if bid not in borough_polys or area > borough_polys[bid][2]:
            borough_polys[bid] = (g, bb, area)

    missing = set(selected_ids) - set(borough_polys.keys())
    if missing:
        raise RuntimeError(f"Missing admin boundaries in GeoPackage: {missing}")

    min_s = min(v[1][0] for v in borough_polys.values())
    min_w = min(v[1][1] for v in borough_polys.values())
    max_n = max(v[1][2] for v in borough_polys.values())
    max_e = max(v[1][3] for v in borough_polys.values())

    road_rows = cur.execute(
        "SELECT osm_id, name, geom FROM gis_osm_roads_free "
        "WHERE fclass IN ('residential', 'unclassified', 'living_street', 'tertiary') "
        "AND name IS NOT NULL AND name != ''"
    ).fetchall()

    roads_by_id = {bid: [] for bid in selected_ids}
    for osm_id, name, blob in road_rows:
        g = parse_gpkg_geom(blob)
        if not g or g["type"] != "LineString" or len(g["coordinates"]) < 2:
            continue
        coords = simplify_line(g["coordinates"])
        mid = coords[len(coords) // 2]
        lon, lat = mid[0], mid[1]
        if lat < min_s or lat > max_n or lon < min_w or lon > max_e:
            continue
        for bid, (bg, bbb, _) in borough_polys.items():
            if point_in_geom(lon, lat, bg, bbb):
                roads_by_id[bid].append((osm_id, name, coords, lon, lat))
                break

    conn.close()
    print(f"Loaded {len(borough_polys)} borough boundaries & OSM residential roads:")
    for bid in sorted(selected_ids):
        print(f"  {bid:16s}: {len(roads_by_id[bid]):4d} segments")
    return borough_polys, roads_by_id


# ==============================================================================
# SHARED CHUNK BUILDERS
# ==============================================================================

def write_chunk(bid, bname, bbbox, spots, cpz_zones, coverage):
    bs, bw, bn, be = bbbox
    out_file = f"{OUT_DIR}/{bid}.json"
    with open(out_file, "w") as f:
        json.dump(
            {"id": bid, "name": bname, "spots": spots, "cpzZones": cpz_zones},
            f,
            separators=(",", ":"),
        )
    kb = os.path.getsize(out_file) / 1024
    free_n = sum(1 for s in spots if s["restrictionRaw"] == "free-uncontrolled-street")
    cpz_n = sum(1 for s in spots if s["restrictionRaw"] == "cpz-controlled")
    paid_n = sum(1 for s in spots if s["restrictionRaw"] not in ("free-uncontrolled-street", "cpz-controlled") and s["category"] == "street-zone")
    cp_n = sum(1 for s in spots if s["category"] == "car-park")
    print(f"[BUILT] {bname:16s} | {len(spots):4d} spots ({free_n:4d} free, {cpz_n:4d} CPZ, {paid_n:3d} paid, {cp_n:2d} carparks) | {len(cpz_zones):2d} polys | {kb:6.1f} KB")
    return {
        "id": bid,
        "name": bname,
        "file": f"./data/areas/{bid}.json",
        "bbox": [round(bs, 4), round(bw, 4), round(bn, 4), round(be, 4)],
        "streetCount": len(spots),
        "cpzCount": len(cpz_zones),
        "coverage": coverage,
    }


def build_polygon_borough(bid, bname, bbbox, roads, cpz_polys, extra_spots=None):
    # Precompute bbox for each CPZ polygon
    indexed = []
    cpz_zones_out = []
    for i, z in enumerate(cpz_polys):
        simp = simplify_poly(z["geometry"], step=3, max_pts=80)
        bb = geom_bbox(simp)
        if not bb:
            continue
        indexed.append((z, simp, bb))
        cpz_zones_out.append({
            "id": f"{bid}-cpz-{i+1}",
            "code": z["code"],
            "name": z["name"],
            "weekdayHours": z["times"],
            "saturdayHours": z["times"],
            "timesOfOperation": z["times"],
            "geometry": simp,
        })

    grouped = defaultdict(list)
    for _, name, coords, lon, lat in roads:
        grouped[norm_street(name)].append((name, coords, lon, lat))

    spots = []
    for idx, (skey, segs) in enumerate(grouped.items()):
        display_name = segs[0][0]
        lines = [c for _, c, _, _ in segs]
        mid_lon, mid_lat = lines[0][len(lines[0]) // 2]
        geom = {"type": "LineString", "coordinates": lines[0]} if len(lines) == 1 else {"type": "MultiLineString", "coordinates": lines}

        matched = None
        for _, _, slon, slat in segs:
            for z, zg, zbb in indexed:
                if point_in_geom(slon, slat, zg, zbb):
                    matched = z
                    break
            if matched:
                break

        if not matched:
            spots.append({
                "id": f"{bid}-st-{idx+1}",
                "source": bid,
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"Uncontrolled Residential Street · {bname}",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "free-uncontrolled-street",
                "timesOfOperation": "",
            })
        else:
            spots.append({
                "id": f"{bid}-st-{idx+1}",
                "source": bid,
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"{matched['name']} · {bname}",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "cpz-controlled",
                "timesOfOperation": matched["times"],
                "cpz": matched["code"],
                "bankHolidayFree": matched.get("bankHolidayFree", True),
            })

    if extra_spots:
        spots.extend(extra_spots)

    return write_chunk(bid, bname, bbbox, spots, cpz_zones_out, "street-cpz")


def build_street_map_borough(bid, bname, bbbox, roads, street_map, extra_spots=None):
    grouped = defaultdict(list)
    for _, name, coords, lon, lat in roads:
        grouped[norm_street(name)].append((name, coords, lon, lat))

    zone_pts = defaultdict(list)
    for skey, segs in grouped.items():
        cands = street_map.get(skey)
        if cands and len(set(c["code"] for c in cands)) == 1:
            zone_pts[cands[0]["code"]].append((segs[0][2], segs[0][3]))
    zone_centroids = {
        code: (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        for code, pts in zone_pts.items()
    }

    spots = []
    for idx, (skey, segs) in enumerate(grouped.items()):
        display_name = segs[0][0]
        lines = [c for _, c, _, _ in segs]
        mid_lon, mid_lat = lines[0][len(lines[0]) // 2]
        geom = {"type": "LineString", "coordinates": lines[0]} if len(lines) == 1 else {"type": "MultiLineString", "coordinates": lines}

        cands = street_map.get(skey)
        if not cands:
            spots.append({
                "id": f"{bid}-st-{idx+1}",
                "source": bid,
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"Uncontrolled Residential Street · {bname}",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "free-uncontrolled-street",
                "timesOfOperation": "",
            })
        else:
            best = cands[0]
            if len(cands) > 1:
                best_d = 999.0
                for c in cands:
                    cen = zone_centroids.get(c["code"])
                    if cen:
                        d = (cen[0] - mid_lon) ** 2 + (cen[1] - mid_lat) ** 2
                        if d < best_d:
                            best_d = d
                            best = c
            sp = {
                "id": f"{bid}-st-{idx+1}",
                "source": bid,
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"{best['name']} · {bname}",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": best.get("restrictionRaw", "cpz-controlled"),
                "timesOfOperation": best["hours"],
                "bankHolidayFree": best.get("bankHolidayFree", True),
            }
            if best.get("code"):
                sp["cpz"] = best["code"]
            if best.get("maximumStay"):
                sp["maximumStay"] = best["maximumStay"]
            if best.get("cashlessCode"):
                sp["cashlessCode"] = best["cashlessCode"]
            if best.get("tariff"):
                sp["tariff"] = best["tariff"]
            spots.append(sp)

    if extra_spots:
        spots.extend(extra_spots)

    return write_chunk(bid, bname, bbbox, spots, [], "street-cpz")


# ==============================================================================
# GROUP A — POLYGON BOROUGHS (8)
# ==============================================================================

def load_brent():
    j = fetch_json("https://www.brent.gov.uk/-/media/maps/external/cpz.json", timeout=30)
    out = []
    for f in j.get("features") or []:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        status = str(p.get("status") or "").strip().lower()
        if status and "operational" not in status:
            continue
        code = str(p.get("CPZ") or p.get("acolaid_co") or "CPZ").strip()
        raw_h = " ".join(x for x in [str(p.get("operational_days") or ""), str(p.get("operational_times") or "")] if x.strip())
        if not raw_h:
            raw_h = str(p.get("Operational") or "")
        times, _ = normalize_hours(raw_h, fallback="Mon-Fri 08:30-18:30")
        bh_text = str(p.get("bank_holiday") or "").lower()
        bh_free = "do not apply" in bh_text or "not apply" in bh_text or bh_text == ""
        out.append({"code": f"BT-{code}", "name": f"Brent Zone {code}", "times": times, "bankHolidayFree": bh_free, "geometry": g})
    return out


def load_hackney():
    url = "https://map2.hackney.gov.uk/geoserver/ows?service=WFS&version=2.0&request=GetFeature&outputFormat=application/json&SrsName=EPSG:4326&typeName=parking:controlled_parking_zone"
    j = fetch_json(url, timeout=30)
    out = []
    for f in j.get("features") or []:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        raw_z = str(p.get("zone") or p.get("icpz_code") or "HK").strip()
        code = re.sub(r"^Zone\s+", "", raw_z, flags=re.I).strip()
        times, _ = normalize_hours(p.get("controlled_hours"), fallback="Mon-Fri 08:30-18:30")
        out.append({"code": f"HK-{code}", "name": f"Hackney {raw_z}", "times": times, "bankHolidayFree": False, "geometry": g})
    return out


def _geom_maybe_osgb36_to_wgs84(geom):
    def conv(obj):
        if isinstance(obj, list) and len(obj) >= 2 and isinstance(obj[0], (int, float)) and isinstance(obj[1], (int, float)):
            x, y = obj[0], obj[1]
            if abs(x) > 180 or abs(y) > 90:
                lon, lat = osgb36_to_wgs84(x, y)
                return [round(lon, 5), round(lat, 5)]
            return [round(x, 5), round(y, 5)]
        if isinstance(obj, list):
            return [conv(c) for c in obj]
        return obj
    return {"type": geom["type"], "coordinates": conv(geom["coordinates"])}


def load_southwark():
    q = urllib.parse.quote('/tables/features.json?q=SELECT * FROM "/NamedMaps/NamedMaps/Existing_Southwark_CPZs"&pageLength=100&outputCrs=EPSG:4326')
    url = f"https://geomap.southwark.gov.uk/connect/analyst/controller/connectProxy/rest/Spatial/FeatureService?url={q}"
    j = fetch_json(url, timeout=30)
    empty_codes = {"old kent road": "OKR", "queens road": "QR", "dulwich village": "DV", "nunhead": "NH", "rpz clink street": "CS"}
    out = []
    for f in j.get("features") or []:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        g = _geom_maybe_osgb36_to_wgs84(g)
        zname = str(p.get("Zone_name") or "").strip()
        zcode = str(p.get("Zone") or "").strip()
        if not zcode:
            zcode = empty_codes.get(zname.lower(), re.sub(r"[^A-Z0-9]+", "", zname.upper())[:4] or "SW")
        days = str(p.get("Days_of_operation") or "").strip()
        hrs = str(p.get("Hours_of_operation") or "").strip()
        if zcode == "C1":
            times = "Mon-Sun 08:00-23:00"
        elif "clink" in zname.lower() or "all times" in hrs.lower():
            times = "Mon-Sun 00:00-24:00"
        else:
            combined = f"{days} | {hrs}" if ("," in days and "," in hrs) else f"{days} {hrs}"
            times, _ = normalize_hours(combined, fallback="Mon-Fri 08:30-18:30")
        out.append({"code": f"SW-{zcode}", "name": f"Southwark {zname or zcode} CPZ", "times": times, "bankHolidayFree": False, "geometry": g})
    return out


def load_redbridge():
    arr = fetch_json("https://my.redbridge.gov.uk/map/ajaxmap/GetFeatures?layerId=5&layerName=permit-parking-zones", timeout=30)
    out = []
    for item in arr:
        geom_raw = item.get("geometry") or {}
        polys_raw = geom_raw.get("polygons") or []
        polys = []
        for poly in polys_raw:
            outer = poly.get("outerRing") or []
            if len(outer) < 3:
                continue
            ext = [[round(pt["lng"], 5), round(pt["lat"], 5)] for pt in outer]
            if ext[0] != ext[-1]:
                ext.append(ext[0])
            rings = [ext]
            for inner in poly.get("innerRings") or []:
                if len(inner) >= 3:
                    ir = [[round(pt["lng"], 5), round(pt["lat"], 5)] for pt in inner]
                    if ir[0] != ir[-1]:
                        ir.append(ir[0])
                    rings.append(ir)
            polys.append(rings)
        if not polys:
            continue
        geom = {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
        title = str(item.get("title") or "Redbridge CPZ").strip()
        desc = strip_tags(re.split(r"<p", str(item.get("description") or ""), maxsplit=1)[0])
        m_code = re.search(r"\(([A-Z0-9-]+)\)", desc)
        code = m_code.group(1) if m_code else re.sub(r"[^A-Z0-9]+", "", title.upper())[:4]
        times_raw = desc.replace(f"({code})", " ")
        times_raw = re.split(r"Display\s+times", times_raw, flags=re.I)[0]
        times, _ = normalize_hours(times_raw, fallback="Mon-Fri 08:30-18:30")
        out.append({"code": f"RB-{code}", "name": f"Redbridge {title}", "times": times, "bankHolidayFree": True, "geometry": geom})
    return out


def load_hillingdon():
    feats = fetch_arcgis_all("https://services1.arcgis.com/vBu1s2ZA7rxzmHBD/arcgis/rest/services/Car_Park__CPZ_and_Railways_WFL1/FeatureServer/4")
    polys = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("Zones") or p.get("Name") or "PMS").strip()
        if code.upper() == "TOWN CENTRE SCHEME":
            code = "TC"
        name = str(p.get("Name") or f"Zone {code}").strip()
        times, _ = normalize_hours(p.get("Times"), fallback="Mon-Fri 09:00-17:00")
        polys.append({"code": f"HI-{code}", "name": f"Hillingdon {name}", "times": times, "bankHolidayFree": True, "geometry": g})

    # Also load Layer 8 Council Car Parks!
    cp_spots = []
    try:
        cp_feats = fetch_arcgis_all("https://services1.arcgis.com/vBu1s2ZA7rxzmHBD/arcgis/rest/services/Car_Park__CPZ_and_Railways_WFL1/FeatureServer/8")
        for i, f in enumerate(cp_feats):
            p = f.get("properties") or {}
            g = f.get("geometry")
            if not g:
                continue
            bb = geom_bbox(g)
            if not bb:
                continue
            lat, lon = round((bb[0] + bb[2]) / 2, 5), round((bb[1] + bb[3]) / 2, 5)
            cp_name = str(p.get("CAR_PARK") or p.get("LABEL") or f"Car Park {i+1}").strip()
            spaces = p.get("SPACES")
            pc = str(p.get("POSTCODE") or "").strip()
            cp_spots.append({
                "id": f"hillingdon-cp-{i+1}",
                "source": "hillingdon",
                "category": "car-park",
                "name": cp_name,
                "subtitle": f"Council Car Park · {pc}" if pc else "Council Car Park",
                "lat": lat,
                "lon": lon,
                "spaces": int(spaces) if spaces else None,
                "restrictionRaw": "off-street car park",
                "timesOfOperation": str(p.get("OPEN_HOURS") or "24 hours").strip() or "24 hours",
                "maximumStay": str(p.get("MAX_STAY") or "").strip() or None,
                "postcode": pc or None,
                "fee": "yes",
                "tariff": str(p.get("PRICES") or "See entrance tariff board.").strip(),
            })
            cp_spots[-1] = {k: v for k, v in cp_spots[-1].items() if v is not None}
    except Exception as e:
        print(f"  [WARN] Hillingdon car parks skipped: {e}")

    return polys, cp_spots


def load_sutton():
    url = "https://sutton.statmap.co.uk/map/wfs.svc/open_data_lbs_wms?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&typename=statmap:controlled_parking_zones"
    xml = fetch_text(url, timeout=45)
    out = []
    members = re.findall(r"<statmap:controlled_parking_zones\b[^>]*>(.*?)</statmap:controlled_parking_zones>", xml, re.S)
    if not members:
        members = re.findall(r"<gml:featureMember>(.*?)</gml:featureMember>", xml, re.S)
    for fm in members:
        g = parse_gml_polygons_osgb36(fm)
        if not g:
            continue
        m_name = re.search(r"<statmap:name>(.*?)</statmap:name>", fm, re.S)
        raw_name = strip_tags(m_name.group(1)) if m_name else "Sutton CPZ"
        m_code = re.search(r"\(([A-Z0-9]+)\)|^([A-Z]{2}\d)\b", raw_name)
        code = (m_code.group(1) or m_code.group(2)) if m_code else "SU"
        times, _ = normalize_hours(raw_name, fallback="Mon-Fri 08:00-18:30")
        clean_name = re.sub(r"\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun).*$", "", raw_name, flags=re.I).strip(" -")
        out.append({"code": f"SU-{code}", "name": f"Sutton {clean_name}", "times": times, "bankHolidayFree": True, "geometry": g})
    return out


def load_traffweb_twpzones(slug, prefix, bname, fallback, bh_free=True):
    myo = ",".join(str(i) for i in range(1, 200))
    url = f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=twpzones&DTO={TRAFFWEB_DTO}&MYORDERS={myo}"
    xml = fetch_text(url, timeout=35)
    out = []
    for fm in re.findall(r"<gml:featureMember>(.*?)</gml:featureMember>", xml, re.S):
        g = parse_gml_polygons_osgb36(fm)
        if not g:
            continue
        m_nm = re.search(r"<ms:polyname>(.*?)</ms:polyname>", fm, re.S)
        m_info = re.search(r"<ms:poly_info>(.*?)</ms:poly_info>", fm, re.S)
        m_code = re.search(r"<ms:(?:poly_code|zone_code|code|permit_code)>(.*?)</ms:", fm, re.S)
        nm = strip_tags(m_nm.group(1)) if m_nm else f"{bname} CPZ"
        info = strip_tags(m_info.group(1)) if m_info else ""
        # Skip non-CPZ hospital footprints with empty hours
        if slug == "enfield" and not info and "CPZ" not in nm.upper():
            continue
        code = strip_tags(m_code.group(1)).upper() if m_code else re.sub(r"[^A-Z0-9]+", "", nm.replace("CPZ", "").upper())[:4]
        times, bh_hint = normalize_hours(info, fallback=fallback)
        out.append({
            "code": f"{prefix}-{code}",
            "name": f"{bname} {nm.title() if nm.isupper() else nm}",
            "times": times,
            "bankHolidayFree": bh_free if bh_hint is None else bh_hint,
            "geometry": g,
        })
    return out


# ==============================================================================
# GROUP B — TRAFFWEB WFS STREET-ORDER BOROUGHS (5)
# ==============================================================================

def scrape_greenwich_directory():
    """Scrape all ~35 CPZ records from Greenwich Directory 71 -> {zone_code: (name, hours)}."""
    records = {}
    rec_urls = set()
    for page in (1, 2, 3):
        try:
            h = fetch_text(f"https://www.royalgreenwich.gov.uk/directory/71/controlled_parking_zones_cpz?page={page}", timeout=15)
            found = re.findall(r'href="([^"]*directory_record/\d+/[^"]+)"', h)
            if not found:
                break
            for u in found:
                rec_urls.add(u if u.startswith("http") else "https://www.royalgreenwich.gov.uk" + u)
        except Exception:
            break

    def fetch_rec(u):
        try:
            rh = fetch_text(u, timeout=12)
            kv = {}
            for k_raw, v_raw in re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", rh, re.S | re.I):
                kv[strip_tags(k_raw).lower()] = strip_tags(v_raw)
            code = (kv.get("zone code") or "").strip().upper()
            name = (kv.get("zone name") or "").strip()
            days = (kv.get("days of operation") or "").strip()
            times_raw = (kv.get("times of operation") or "").strip()
            if code:
                hrs, _ = normalize_hours(f"{days} {times_raw}", fallback="Mon-Sat 09:00-18:30")
                return (code, name, hrs)
        except Exception:
            pass
        return None

    with ThreadPoolExecutor(max_workers=10) as ex:
        for res in ex.map(fetch_rec, sorted(rec_urls)):
            if res:
                records[res[0]] = (res[1], res[2])
    print(f"  Greenwich Directory 71: {len(records)} official CPZ schedules.")
    return records


def _extract_zone_code(text):
    # Match "Zone BHA", "(Zone_RO7)", "(Zone_EO)", "Zone G", "(E)"
    for pat in (
        r"\bZone[_\s]+([A-Z0-9]{1,5})\b",
        r"\(\s*Zone[_\s]+([A-Z0-9]{1,5})\s*\)",
        r"\(([A-Z]{1,3}\d?)\)\s*$",
    ):
        m = re.search(pat, text, re.I)
        if m:
            c = m.group(1).upper()
            if c not in ("ONLY", "BAY", "MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN", "AT"):
                return c
    return ""


def load_traffweb_orders(slug, prefix, bname, ordersr_ids, ordersl_ids, fallback, bh_free=True, zone_lookup=None, probe_extra=False):
    # Optionally discover extra permit/CPZ order IDs in 1085..1130
    extra_l = []
    if probe_extra:
        def _probe(oid):
            u = f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&TYPENAME=ordersl&MAXFEATURES=1&DTO={TRAFFWEB_DTO}&MYORDERS={oid}&PROPERTYNAME=order_type,restriction"
            try:
                r = fetch_text(u, timeout=8)
                ot = re.search(r"<ms:order_type>([^<]+)</ms:order_type>", r)
                if ot and any(k in ot.group(1).lower() for k in ("permit", "cpz", "resident", "pay", "shared")):
                    return oid
            except Exception:
                pass
            return None
        with ThreadPoolExecutor(max_workers=12) as ex:
            extra_l = [x for x in ex.map(_probe, range(1085, 1130)) if x]
        if extra_l:
            print(f"  {slug}: discovered extra ordersl IDs: {extra_l}")

    jobs = [("ordersr", oid) for oid in ordersr_ids] + [("ordersl", oid) for oid in (ordersl_ids + extra_l)]

    def fetch_job(job):
        layer, oid = job
        u = (
            f"https://mapserver.traffweb.app/cgi-bin/{slug}/parkmap?SERVICE=WFS&VERSION=1.1.0"
            f"&REQUEST=GetFeature&TYPENAME={layer}&DTO={TRAFFWEB_DTO}&MYORDERS={oid}"
            f"&PROPERTYNAME=street_name,order_type,restriction"
        )
        try:
            xml = fetch_text(u, timeout=30)
        except Exception as e:
            print(f"  [WARN] {slug} {layer}/{oid}: {e}")
            return []
        rows = []
        for fm in re.findall(r"<gml:featureMember>(.*?)</gml:featureMember>", xml, re.S):
            ms = re.search(r"<ms:street_name>([^<]+)</ms:street_name>", fm)
            if not ms:
                continue
            st = unesc(ms.group(1)).strip()
            ot_m = re.search(r"<ms:order_type>([^<]+)</ms:order_type>", fm)
            re_m = re.search(r"<ms:restriction>([^<]+)</ms:restriction>", fm)
            ot = unesc(ot_m.group(1)).strip() if ot_m else ""
            rest = unesc(re_m.group(1)).strip() if re_m else ""
            rows.append((layer, st, ot, rest))
        return rows

    # Prioritize: ordersr Permit Parking Area (4) > Resident Permit (3) > Permit/Shared (2) > Payment (1)
    best_by_street = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for rows in ex.map(fetch_job, jobs):
            for layer, st, ot, rest in rows:
                skey = norm_street(st)
                if len(skey) < 3:
                    continue
                low = (ot + " " + rest).lower()
                if layer == "ordersr":
                    prio = 4
                elif "resident" in low and "permit" in low:
                    prio = 3
                elif "permit" in low or "cpz" in low or "voucher" in low or "disc" in low:
                    prio = 2
                else:
                    prio = 1

                # Pick best clause if dual-use bay ("A/B")
                chosen_text = rest or ot
                if "/" in chosen_text:
                    halves = [h.strip() for h in chosen_text.split("/") if h.strip()]
                    perm_halves = [h for h in halves if "permit" in h.lower() or "resident" in h.lower()]
                    if perm_halves:
                        chosen_text = perm_halves[0]

                zcode = _extract_zone_code(chosen_text) or _extract_zone_code(rest) or _extract_zone_code(ot)
                has_explicit_time = bool(re.search(r"\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)", chosen_text, re.I))
                score = prio * 10 + (3 if zcode else 0) + (2 if has_explicit_time else 0)

                prev = best_by_street.get(skey)
                if prev and prev[0] >= score:
                    continue

                hrs, bh_hint = normalize_hours(chosen_text, fallback="")
                zname = ""
                if not hrs and zcode and zone_lookup and zcode in zone_lookup:
                    zname, hrs = zone_lookup[zcode]
                elif zcode and zone_lookup and zcode in zone_lookup:
                    zname = zone_lookup[zcode][0]
                if not hrs:
                    hrs, bh_hint2 = normalize_hours(ot, fallback=fallback)
                    if bh_hint is None:
                        bh_hint = bh_hint2

                display_label = f"{bname} Zone {zcode}" if zcode else (f"{bname} {ot[:38]}" if ot else f"{bname} CPZ")
                if zname:
                    display_label = f"{bname} {zname} ({zcode})"
                best_by_street[skey] = (score, {
                    "code": f"{prefix}-{zcode}" if zcode else "",
                    "name": display_label,
                    "hours": hrs,
                    "restrictionRaw": "cpz-controlled",
                    "bankHolidayFree": bh_free if bh_hint is None else bh_hint,
                })

    street_map = {k: [v[1]] for k, v in best_by_street.items()}
    print(f"  Traffweb {slug}: extracted {len(street_map)} controlled streets.")
    return street_map


# ==============================================================================
# GROUP C — COUNCIL STREET / COORDINATE LOOKUPS (WANDSWORTH & BROMLEY)
# ==============================================================================

def load_wandsworth(wandsworth_roads):
    osm_streets = {}
    for _, name, _, _, _ in wandsworth_roads:
        osm_streets.setdefault(norm_street(name), name)

    # Step 1: discover controlled street names via ?street=a..z
    def fetch_alpha(ch):
        try:
            h = fetch_text(f"https://www.wandsworth.gov.uk/parking/parking-zones/find-parking-zones/?street={ch}", timeout=20)
            return re.findall(r'href="\?street=([^"&]+)&amp;isexact=true"', h, re.I) + re.findall(r'href="\?street=([^"&]+)&isexact=true"', h, re.I)
        except Exception as e:
            print(f"  [WARN] Wandsworth alpha {ch}: {e}")
            return []

    found_names = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        for lst in ex.map(fetch_alpha, "abcdefghijklmnopqrstuvwxyz"):
            for enc in lst:
                nm = urllib.parse.unquote_plus(unesc(enc)).strip()
                if nm:
                    found_names[norm_street(nm)] = nm

    matched_keys = sorted(set(osm_streets.keys()) & set(found_names.keys()))
    print(f"  Wandsworth controlled names: {len(found_names)} total, {len(matched_keys)} matching OSM residential streets.")

    cache = {}
    if os.path.exists(WANDSWORTH_CACHE):
        try:
            cache = json.load(open(WANDSWORTH_CACHE))
        except Exception:
            cache = {}

    todo = [k for k in matched_keys if k not in cache]
    if todo:
        print(f"  Fetching {len(todo)} Wandsworth street detail pages (cached: {len(cache)})...")
        def fetch_detail(skey):
            q = urllib.parse.quote(found_names[skey])
            try:
                h = fetch_text(f"https://www.wandsworth.gov.uk/parking/parking-zones/find-parking-zones/?street={q}&isexact=true", timeout=15)
                txt = strip_tags(h)
                m_cpz = re.search(r"CPZ:\s*\(([^)]+)\)\s*[-–—]?\s*([A-Za-z0-9\s'&-]{2,40}?)(?=\s+(?:Even|Odd|Flat|All|Days|Hours|Please|Part|\d))", txt, re.I)
                m_days = re.search(r"Days of control:\s*([^:]{3,60}?)(?=\s+Hours|\s+Pay|\s+Maximum|\s+CPZ|$)", txt, re.I)
                m_hrs = re.search(r"Hours of control:\s*([^:]{3,60}?)(?=\s+Pay|\s+Maximum|\s+Days|\s+CPZ|\s+Please|$)", txt, re.I)
                m_max = re.search(r"Maximum stay:\s*([A-Za-z0-9\s]{1,20}?)(?=\s+Days|\s+Hours|\s+CPZ|\s+Please|$)", txt, re.I)
                if not m_cpz:
                    return (skey, None)
                zcode = m_cpz.group(1).strip().upper()
                zname = m_cpz.group(2).strip(" -–")
                days = m_days.group(1).strip() if m_days else "Monday - Friday"
                hrs = m_hrs.group(1).strip() if m_hrs else "9.30am - 4.30pm"
                norm_h, _ = normalize_hours(f"{days} {hrs}", fallback="Mon-Fri 09:30-16:30")
                return (skey, {
                    "code": f"WA-{zcode}",
                    "name": f"Wandsworth Zone {zcode} – {zname}",
                    "hours": norm_h,
                    "maximumStay": m_max.group(1).strip() if m_max else "",
                    "bankHolidayFree": True,
                })
            except Exception:
                return (skey, "__ERR__")

        done = 0
        errs = 0
        with ThreadPoolExecutor(max_workers=12) as ex:
            for skey, info in ex.map(fetch_detail, todo):
                done += 1
                if info == "__ERR__":
                    errs += 1
                else:
                    cache[skey] = info
                if done % 200 == 0 or done == len(todo):
                    with open(WANDSWORTH_CACHE, "w") as f:
                        json.dump(cache, f)
                    print(f"    Wandsworth progress: {done}/{len(todo)} (errors: {errs})")

    street_map = {}
    for k in matched_keys:
        if cache.get(k):
            street_map[k] = [cache[k]]
    print(f"  Wandsworth parsed {len(street_map)} controlled streets.")
    return street_map


def scrape_bromley_zone_hours():
    zone_hours = {"A": "Mon-Sat 08:30-18:30"}
    try:
        h = fetch_text("https://www.bromley.gov.uk/homepage/195/parking-permit-information-and-charges", timeout=20)
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", h, re.S | re.I):
            tds = [strip_tags(x) for x in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
            if len(tds) >= 4 and tds[1] and tds[2] and tds[3]:
                zcode = tds[1].strip().upper()
                if "special" in tds[2].lower() or "see below" in tds[2].lower():
                    continue
                hrs, _ = normalize_hours(f"{tds[3]} {tds[2]}", fallback="")
                if hrs:
                    for sub in re.split(r"[/,]", zcode):
                        sc = sub.strip()
                        if sc:
                            zone_hours[sc] = hrs
    except Exception as e:
        print(f"  [WARN] Bromley charges table: {e}")
    return zone_hours


def scrape_bromley_dir28_paid():
    """Scrape Bromley Directory 28 (~193 on-street paid-for streets) -> {norm_street: info}."""
    rec_urls = set()
    def fetch_ch(ch):
        try:
            h = fetch_text(f"https://www.bromley.gov.uk/directory/28/a-to-z/{ch}", timeout=12)
            return re.findall(r'href="(/directory-record/\d+/[^"]+)"', h)
        except Exception:
            return []
    with ThreadPoolExecutor(max_workers=10) as ex:
        for lst in ex.map(fetch_ch, "ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
            for u in lst:
                rec_urls.add("https://www.bromley.gov.uk" + u)

    def fetch_rec(u):
        try:
            rh = fetch_text(u, timeout=12)
            m_h1 = re.search(r"<h1[^>]*>(.*?)</h1>", rh, re.S | re.I)
            title = strip_tags(m_h1.group(1)) if m_h1 else ""
            st = re.split(r"[,(]", title)[0].strip()
            kv = {}
            for k_raw, v_raw in re.findall(r"<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>", rh, re.S | re.I):
                kv[strip_tags(k_raw).lower()] = strip_tags(v_raw)
            hrs_raw = kv.get("hours of operation") or ""
            hrs, _ = normalize_hours(hrs_raw, fallback="Mon-Fri 08:00-18:30")
            ringgo = kv.get("ringgo") or ""
            m_rg = re.search(r"zone\s*number\s*(\d+)", ringgo, re.I)
            chg = kv.get("charge per hour (£)") or ""
            mx = kv.get("maximum stay (hours)") or ""
            return (norm_street(st), {
                "code": "",
                "name": f"On-Street Paid Bay ({st})",
                "hours": hrs,
                "restrictionRaw": "paid-for",
                "cashlessCode": m_rg.group(1) if m_rg else "",
                "maximumStay": f"{mx}h" if mx else "",
                "tariff": f"£{chg}/hr" if chg else "",
                "bankHolidayFree": True,
            })
        except Exception:
            return None

    paid_map = {}
    with ThreadPoolExecutor(max_workers=12) as ex:
        for res in ex.map(fetch_rec, sorted(rec_urls)):
            if res and len(res[0]) >= 4:
                paid_map[res[0]] = res[1]
    print(f"  Bromley Directory 28: {len(paid_map)} paid on-street roads.")
    return paid_map


def load_bromley(bromley_roads):
    zone_hours = scrape_bromley_zone_hours()
    paid_map = scrape_bromley_dir28_paid()

    grouped = defaultdict(list)
    for _, name, coords, lon, lat in bromley_roads:
        grouped[norm_street(name)].append((lon, lat))

    cache = {}
    if os.path.exists(BROMLEY_CACHE):
        try:
            cache = json.load(open(BROMLEY_CACHE))
        except Exception:
            cache = {}

    todo = [k for k in grouped.keys() if k not in cache]
    if todo:
        import http.client
        print(f"  Querying Bromley Aurora CPZ sequentially with keep-alive for {len(todo)} streets (cached: {len(cache)})...")
        conn_holder = [http.client.HTTPSConnection("bromley.statmap.co.uk", timeout=15)]
        hdrs = {"User-Agent": UA, "Connection": "keep-alive"}

        def query_one(skey):
            lon, lat = grouped[skey][0]
            E, N = wgs84_to_osgb36(lon, lat)
            q = urllib.parse.quote(f"x={int(round(E))};y={int(round(N))};id=0")
            path = f"/map/Cluster.svc/getpage?script=%5CAurora%5CParking_CPZ_Cluster.AuroraScript$&taskId=CPZ_id&format=js&updateOnly=true&query={q}"
            for attempt in range(2):
                try:
                    conn = conn_holder[0]
                    conn.request("GET", path, headers=hdrs)
                    resp = conn.getresponse()
                    raw = resp.read().decode("utf-8", errors="replace")
                    if resp.status != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    m = re.search(r"Your address falls within a CPZ:\s*([^\\<]+)", raw)
                    if not m:
                        return (skey, None)
                    cpz_full = unesc(m.group(1)).strip()
                    mt = re.search(r"Times:\s*([^\\<]+)", raw)
                    times_raw = unesc(mt.group(1)).strip() if mt else ""
                    m_zc = re.search(r"-\s*([A-Z0-9]+)\s*$", cpz_full)
                    zcode = m_zc.group(1).upper() if m_zc else "CPZ"
                    if "special" in times_raw.lower() or not times_raw:
                        hrs = zone_hours.get(zcode, "Mon-Sat 08:30-18:30")
                    else:
                        hrs, _ = normalize_hours(times_raw, fallback=zone_hours.get(zcode, "Mon-Sat 08:30-18:30"))
                    return (skey, {
                        "code": f"BR-{zcode}",
                        "name": f"Bromley {cpz_full}",
                        "hours": hrs,
                        "restrictionRaw": "cpz-controlled",
                        "bankHolidayFree": True,
                    })
                except Exception:
                    try:
                        conn_holder[0].close()
                    except Exception:
                        pass
                    conn_holder[0] = http.client.HTTPSConnection("bromley.statmap.co.uk", timeout=15)
            return (skey, "__ERR__")

        done = 0
        errs = 0
        hits = 0
        for skey in todo:
            _, info = query_one(skey)
            done += 1
            if info == "__ERR__":
                errs += 1
            else:
                cache[skey] = info
                if info is not None:
                    hits += 1
            if done % 250 == 0 or done == len(todo):
                with open(BROMLEY_CACHE, "w") as f:
                    json.dump(cache, f)
                print(f"    Bromley progress: {done}/{len(todo)} (hits: {hits}, errors: {errs})")
        try:
            conn_holder[0].close()
        except Exception:
            pass

    street_map = {}
    for skey in grouped.keys():
        if cache.get(skey):
            street_map[skey] = [cache[skey]]
        elif skey in paid_map:
            street_map[skey] = [paid_map[skey]]
    print(f"  Bromley matched {len(street_map)} controlled/paid streets.")
    return street_map


# ==============================================================================
# MAIN
# ==============================================================================

def upsert_index(new_entries):
    with open(INDEX_PATH, "r") as f:
        data = json.load(f)
    by_id = {a["id"]: a for a in data.get("areas", [])}
    for e in new_entries:
        by_id[e["id"]] = e
    merged = sorted(by_id.values(), key=lambda x: x["name"])
    with open(INDEX_PATH, "w") as f:
        json.dump({"generatedAt": "2026-12-28", "areas": merged}, f, indent=2)
    tot_streets = sum(a["streetCount"] for a in merged)
    tot_polys = sum(a["cpzCount"] for a in merged)
    print(f"\nUpdated {INDEX_PATH}: {len(merged)} Greater London authorities | {tot_streets:,} streets/bays | {tot_polys:,} CPZ polygons.")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    only_env = os.environ.get("ONLY", "").strip()
    if only_env:
        selected = [x.strip() for x in only_env.split(",") if x.strip() in TARGET_BOROUGHS]
    else:
        selected = sorted(TARGET_BOROUGHS.keys())

    borough_polys, roads_by_id = load_target_borough_roads(selected)
    built_metas = []
    greenwich_dir = None

    for bid in selected:
        bname = TARGET_BOROUGHS[bid]
        bbbox = borough_polys[bid][1]
        roads = roads_by_id[bid]
        try:
            if bid == "brent":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_brent()))
            elif bid == "hackney":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_hackney()))
            elif bid == "southwark":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_southwark()))
            elif bid == "redbridge":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_redbridge()))
            elif bid == "hillingdon":
                polys, cp_spots = load_hillingdon()
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, polys, extra_spots=cp_spots))
            elif bid == "sutton":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_sutton()))
            elif bid == "enfield":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_traffweb_twpzones("enfield", "EN", bname, "Mon-Fri 09:00-17:00", True)))
            elif bid == "bexley":
                built_metas.append(build_polygon_borough(bid, bname, bbbox, roads, load_traffweb_twpzones("bexley", "BX", bname, "Mon-Fri 10:00-12:00", True)))
            elif bid == "lewisham":
                sm = load_traffweb_orders("lewisham", "LW", bname, [1029], [1008, 1011, 1014, 1019, 1053, 1057, 1059, 1060, 1063, 1064, 1065, 1066, 1067, 1068, 1069, 1070, 1071], "Mon-Fri 09:00-18:30", True)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "waltham-forest":
                sm = load_traffweb_orders("walthamforest", "WF", bname, [1035], [1012, 1013, 1014, 1018, 1022, 1024], "Mon-Sat 08:00-18:30", True, probe_extra=True)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "greenwich":
                if greenwich_dir is None:
                    greenwich_dir = scrape_greenwich_directory()
                sm = load_traffweb_orders("greenwich", "GR", bname, [1041], [1011, 1013, 1015, 1025, 1032, 1034, 1037, 1039, 1045, 1066, 1067], "Mon-Sat 09:00-18:30", True, zone_lookup=greenwich_dir)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "havering":
                sm = load_traffweb_orders("havering", "HV", bname, [1021], [1011, 1017, 1027, 1029, 1033, 1034, 1059, 1061, 1063, 1064, 1065, 1066], "Mon-Sat 08:30-18:30", False)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "croydon":
                sm = load_traffweb_orders("croydon", "CR", bname, [1032], [1009, 1021, 1024, 1026], "Mon-Sat 09:00-17:00", True)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "wandsworth":
                sm = load_wandsworth(roads)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
            elif bid == "bromley":
                sm = load_bromley(roads)
                built_metas.append(build_street_map_borough(bid, bname, bbbox, roads, sm))
        except Exception as e:
            print(f"[ERR] {bname} failed: {e}", file=sys.stderr)

    if built_metas:
        upsert_index(built_metas)

    if os.environ.get("KEEP_TMP") != "1" and os.path.exists(GPKG_FILE):
        os.remove(GPKG_FILE)


if __name__ == "__main__":
    main()
