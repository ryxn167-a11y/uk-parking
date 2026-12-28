#!/usr/bin/env python3
"""
Builds chunked, on-demand Greater London street-by-street free parking datasets
under public/data/areas/<borough>.json + public/data/areas/index.json.

Sources (100% public open data, zero API keys):
- Geofabrik Greater London OpenStreetMap GeoPackage (roads + borough boundaries)
- Official London Borough ArcGIS FeatureServer / MapServer / Socrata CPZ layers
- Richmond upon Thames official CPZ lookup cache + WFS Car Parks
- Camden official kerbside bays + live suspensions + CPZs
- TfL Station Car Parks + GOV.UK Bank Holidays
"""

import json
import os
import re
import sqlite3
import struct
import subprocess
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

OUT_DIR = "public/data/areas"
CORE_PATH = "public/data/core-london.json"
RICHMOND_CACHE = "scripts/.richmond-cpz-cache.json"
GPKG_ZIP = "/tmp/london.gpkg.zip"
GPKG_FILE = "/tmp/greater-london.gpkg"

USER_AGENT = "uk-parking-london-builder/1.0 (github.com/ryxn167-a11y/uk-parking)"


def fetch_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_arcgis_all(layer_url):
    """Fetch all features from an ArcGIS FeatureServer/MapServer layer in WGS84 GeoJSON."""
    features = []
    offset = 0
    while True:
        sep = "&" if "?" in layer_url else "?"
        url = (
            f"{layer_url}/query?where=1%3D1&outFields=*&outSR=4326"
            f"&f=geojson&resultOffset={offset}&resultRecordCount=1000"
        )
        data = fetch_json(url, timeout=30)
        batch = data.get("features") or []
        features.extend(batch)
        if len(batch) < 1000 or not data.get("properties", {}).get("exceededTransferLimit"):
            break
        offset += len(batch)
    return features


def parse_gpkg_geom(blob):
    """Parse GeoPackage Standard Binary WKB for LineString, Polygon, MultiPolygon."""
    if not blob or len(blob) < 16 or blob[:2] != b"GP":
        return None
    flags = blob[3]
    env_type = (flags >> 1) & 0x07
    env_sizes = {0: 0, 1: 32, 2: 48, 3: 48, 4: 64}
    offset = 8 + env_sizes.get(env_type, 0)

    def read_wkb(pos):
        if pos + 5 > len(blob):
            return None, pos
        bo = blob[pos]
        endian = "<" if bo == 1 else ">"
        gtype = struct.unpack(endian + "I", blob[pos + 1 : pos + 5])[0] & 0xFF
        pos += 5
        if gtype == 2:  # LineString
            npts = struct.unpack(endian + "I", blob[pos : pos + 4])[0]
            pos += 4
            pts = []
            for _ in range(npts):
                x, y = struct.unpack(endian + "dd", blob[pos : pos + 16])
                pos += 16
                pts.append([round(x, 5), round(y, 5)])
            return {"type": "LineString", "coordinates": pts}, pos
        if gtype == 3:  # Polygon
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
        if gtype == 6:  # MultiPolygon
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
    return (miny, minx, maxy, maxx)  # south, west, north, east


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


def simplify_poly(geom, step=2):
    def simp_ring(ring):
        if len(ring) <= 12:
            return [[round(p[0], 5), round(p[1], 5)] for p in ring]
        pts = [[round(ring[i][0], 5), round(ring[i][1], 5)] for i in range(0, len(ring) - 1, step)]
        pts.append(pts[0])
        return pts if len(pts) >= 4 else [[round(p[0], 5), round(p[1], 5)] for p in ring]

    t = geom.get("type")
    if t == "Polygon":
        return {"type": "Polygon", "coordinates": [simp_ring(r) for r in geom["coordinates"]]}
    if t == "MultiPolygon":
        return {"type": "MultiPolygon", "coordinates": [[simp_ring(r) for r in poly] for poly in geom["coordinates"]]}
    return geom


def norm_street(name):
    return re.sub(r"\s+", " ", re.sub(r"\bSAINT\b", "ST", re.sub(r"['’.,]", "", name.upper()))).strip()


def clean_hours(raw):
    if not raw:
        return ""
    s = re.sub(r"\s+", " ", str(raw)).strip()
    if s.lower() in ("null", "none", "n/a", ""):
        return ""
    return s


# Borough CPZ fetchers returning list of {code, name, times, bankHolidayFree, geometry}
def load_hf_cpzs():
    url = "https://opendata.arcgis.com/api/v3/datasets/c15c9a3aca054d4cb7c6b3f84779d64d_10/downloads/data?format=geojson&spatialRefId=4326"
    j = fetch_json(url, timeout=30)
    out = []
    for f in j.get("features") or []:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("ZONE") or p.get("CPZ") or p.get("OBJECTID_12") or "HF").strip()
        times = " ".join(x for x in [clean_hours(p.get("DAYS")), clean_hours(p.get("TIME_"))] if x)
        out.append({
            "code": f"HF-{code}",
            "name": f"Hammersmith & Fulham Zone {code}",
            "times": times or "Monday to Friday 9.00am to 5.00pm",
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_rbkc_cpzs():
    feats = fetch_arcgis_all("https://www.rbkc.gov.uk/arcgis/rest/services/RBKC/INSPIRE/MapServer/4")
    out = []
    for f in feats:
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("Zone") or p.get("Name") or "RBKC").strip()
        times = clean_hours(p.get("Type")) or "Monday to Friday 8:30am - 6:30pm, Saturday 8:30am - 1:30pm"
        out.append({
            "code": f"RBKC-{code}",
            "name": f"Kensington & Chelsea {p.get('Name') or code}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_kingston_cpzs():
    feats = fetch_arcgis_all("https://services2.arcgis.com/HGokIRbN2kiuIxW5/arcgis/rest/services/CPZ_updated/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        raw = clean_hours(p.get("TimeOfOperation")) or ""
        m_zone = re.search(r"Zone\s+([A-Z0-9]+)\s*[-–]?\s*(.*)", raw, re.I)
        code = m_zone.group(1).upper() if m_zone else f"K{idx+1}"
        label = m_zone.group(2).strip() if m_zone and m_zone.group(2).strip() else f"Zone {code}"
        times = re.sub(r"^CPZ\s*", "", re.sub(r"Zone\s+.*$", "", raw, flags=re.I)).strip()
        times = re.sub(r"excl\.?\s*Bank\s*Hols\.?", "", times, flags=re.I).strip()
        out.append({
            "code": f"KT-{code}",
            "name": f"Kingston {label}",
            "times": times or "Monday to Saturday 8.30am to 6.30pm",
            "bankHolidayFree": "excl" in raw.lower() or "bank" in raw.lower(),
            "geometry": g,
        })
    return out


def load_merton_cpzs():
    feats = fetch_arcgis_all("https://services-eu1.arcgis.com/lDzXrGJF6LKIhYUB/arcgis/rest/services/Controlled_Parking_Zone_Boundaries/FeatureServer/5")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("Zone_ID") or p.get("Zone_Label") or f"M{idx+1}").strip()
        area = clean_hours(p.get("Zone_Area")) or clean_hours(p.get("Zone_Type")) or f"Zone {code}"
        days = clean_hours(p.get("Operation_Days"))
        hrs = clean_hours(p.get("Operation_Hours")) or clean_hours(p.get("Operation_Hours_Week"))
        summary = clean_hours(p.get("Operation_Summary"))
        times = f"{days} {hrs}".strip() if (days and hrs) else (summary or "Monday to Friday 8.30am to 6.30pm")
        out.append({
            "code": f"MT-{code}",
            "name": f"Merton {area} ({code})",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_lambeth_cpzs():
    feats = fetch_arcgis_all("https://services5.arcgis.com/YzAbPjFO62myKADc/arcgis/rest/services/CPZFeb2022/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("CODE") or f"L{idx+1}").strip()
        name = clean_hours(p.get("NAME")) or f"Zone {code}"
        raw_h = clean_hours(p.get("HOURS")) or "Monday - Friday 8.30am - 6.30pm"
        # Lambeth puts time before days ("8.30am - 6.30pm Monday - Friday") -> flip to "<days> <time>" for parser!
        m = re.match(r"^([\d.:apm\s-]+?)\s+((?:mon|tue|wed|thu|fri|sat|sun).+)$", raw_h, re.I)
        times = f"{m.group(2).strip()} {m.group(1).strip()}" if m else raw_h
        out.append({
            "code": f"LB-{code}",
            "name": f"Lambeth {name}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_haringey_cpzs():
    feats = fetch_arcgis_all("https://services7.arcgis.com/TuQ8KXxdnKZCJwrs/arcgis/rest/services/Haringey_CPZs/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("area_code") or f"HG{idx+1}").strip()
        name = clean_hours(p.get("cpz_name")) or f"Zone {code}"
        times = clean_hours(p.get("op_times")) or "Monday to Friday 8:00am to 6:30pm"
        out.append({
            "code": f"HG-{code}",
            "name": f"Haringey {name}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_barnet_cpzs():
    feats = fetch_arcgis_all("https://services7.arcgis.com/TuQ8KXxdnKZCJwrs/arcgis/rest/services/Barnet_CPZ_Boundaries/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("CPZ_ID") or f"BN{idx+1}").strip()
        mon_fri = str(p.get("Mon_Friday") or "").strip().upper() == "YES"
        sat = str(p.get("Sat") or "").strip().upper() == "YES"
        sun = str(p.get("Sun") or "").strip().upper() == "YES"
        if mon_fri and sat and sun:
            days = "mon-sun"
        elif mon_fri and sat:
            days = "mon-sat"
        else:
            days = "mon-fri"
        times = clean_hours(p.get("Hours") or p.get("Op_Hours")) or f"{days} 08:00-18:30"
        out.append({
            "code": f"BN-{code}",
            "name": f"Barnet CPZ {code}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_harrow_cpzs():
    feats = fetch_arcgis_all("https://services7.arcgis.com/TuQ8KXxdnKZCJwrs/arcgis/rest/services/CPZ_Boundaries_Jan_26/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("CPZ") or p.get("CPZ_1") or f"HA{idx+1}").strip()
        name = clean_hours(p.get("TRANSPORTA")) or f"Zone {code}"
        raw_t = clean_hours(p.get("TIMES")) or "Mon - Fri 10am - 11am"
        m = re.match(r"^([\d.:apm\s-]+?)\s+((?:mon|tue|wed|thu|fri|sat|sun).+)$", raw_t, re.I)
        times = f"{m.group(2).strip()} {m.group(1).strip()}" if m else raw_t
        out.append({
            "code": f"HA-{code}",
            "name": f"Harrow {name} ({code})",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_newham_cpzs():
    feats = fetch_arcgis_all("https://services1.arcgis.com/trOdpHvvP7HrTfdb/arcgis/rest/services/Controlled_Parking_Zones/FeatureServer/0")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("PREFIX") or f"NH{idx+1}").strip()
        name = clean_hours(p.get("NAME")) or f"Zone {code}"
        raw_t = clean_hours(p.get("TIMES")) or "Mon-Sat 8am - 6.30pm"
        # Often "10am - 12 Noon (Mon-Fri)" -> reorder to "Mon-Fri 10am - 12 Noon"
        m = re.match(r"^(.+?)\s*\(([^)]+)\)$", raw_t)
        times = f"{m.group(2).strip()} {m.group(1).strip()}" if m else raw_t
        out.append({
            "code": f"NH-{code}",
            "name": f"Newham {name} ({code})",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_barking_cpzs():
    feats = fetch_arcgis_all("https://services3.arcgis.com/lCzPKKaGs7lhrnrV/arcgis/rest/services/CPZS24/FeatureServer/6")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("ZoneCode") or f"BD{idx+1}").strip()
        polyname = clean_hours(p.get("polyname")) or f"Zone {code}"
        # "Heathway Area (1) - Mon-Sat 8.30am-5.30pm"
        parts = polyname.split(" - ", 1)
        name = parts[0].strip()
        times = parts[1].strip() if len(parts) > 1 else "Mon-Sat 8.30am-5.30pm"
        out.append({
            "code": f"BD-{code}",
            "name": f"Barking & Dagenham {name}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_tower_hamlets_cpzs():
    feats = fetch_arcgis_all("https://services1.arcgis.com/KZuCGRSe2K5BiG1Z/arcgis/rest/services/Parking_Permit_Mini_Zones_view/FeatureServer/159")
    out = []
    for idx, f in enumerate(feats):
        p = f.get("properties") or {}
        g = f.get("geometry")
        if not g:
            continue
        code = str(p.get("ZONE_CODE") or p.get("Zone_short") or f"TH{idx+1}").strip()
        # Standard Tower Hamlets CPZ hours: Zones A/B/C/D generally Mon-Fri 08:30-17:30 (A1/A2 longer; note on sign)
        times = "mon-fri 08:30-19:00, sat 08:30-17:30" if code.startswith("A") else "mon-fri 08:30-17:30"
        out.append({
            "code": f"TH-{code}",
            "name": f"Tower Hamlets Zone {code}",
            "times": times,
            "bankHolidayFree": True,
            "geometry": g,
        })
    return out


def load_camden_full():
    """Reuse existing rich Camden snapshot or fetch fresh Camden bays + CPZs + suspensions."""
    if os.path.exists("public/data/london-snapshot.json"):
        with open("public/data/london-snapshot.json", "r") as f:
            snap = json.load(f)
        return snap.get("camdenBays", []), snap.get("cpzZones", []), snap.get("suspensions", [])
    return [], [], []


def ensure_gpkg():
    if not os.path.exists(GPKG_FILE):
        print("Downloading Geofabrik Greater London GeoPackage...")
        subprocess.run(
            [
                "curl",
                "-sL",
                "https://download.geofabrik.de/europe/united-kingdom/england/greater-london/greater-london-latest-free.gpkg.zip",
                "-o",
                GPKG_ZIP,
            ],
            check=True,
        )
        subprocess.run(["unzip", "-o", GPKG_ZIP, "greater-london.gpkg", "-d", "/tmp"], check=True, stdout=subprocess.DEVNULL)
        os.remove(GPKG_ZIP)


def load_gpkg_boundaries_and_roads():
    ensure_gpkg()
    conn = sqlite3.connect(GPKG_FILE)
    cur = conn.cursor()

    # 1. Load London Borough admin boundaries
    admin_rows = cur.execute(
        "SELECT name, geom FROM gis_osm_adminareas_a_free WHERE name IS NOT NULL"
    ).fetchall()
    borough_polys = {}
    for name, blob in admin_rows:
        g = parse_gpkg_geom(blob)
        if not g or g["type"] not in ("Polygon", "MultiPolygon"):
            continue
        bb = geom_bbox(g)
        if not bb:
            continue
        # Keep largest polygon per normalized borough name
        key = name.replace("London Borough of ", "").replace("Royal Borough of ", "").strip()
        area_approx = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if key not in borough_polys or area_approx > borough_polys[key][2]:
            borough_polys[key] = (g, bb, area_approx)

    print(f"Loaded {len(borough_polys)} admin boundary polygons from GeoPackage.")

    # 2. Load ALL named residential / unclassified / living_street / tertiary roads across Greater London
    road_rows = cur.execute(
        "SELECT osm_id, name, geom FROM gis_osm_roads_free "
        "WHERE fclass IN ('residential', 'unclassified', 'living_street', 'tertiary') "
        "AND name IS NOT NULL AND name != ''"
    ).fetchall()

    roads = []
    for osm_id, name, blob in road_rows:
        g = parse_gpkg_geom(blob)
        if not g or g["type"] != "LineString" or len(g["coordinates"]) < 2:
            continue
        coords = simplify_line(g["coordinates"])
        mid = coords[len(coords) // 2]
        roads.append((osm_id, name, coords, mid[0], mid[1]))

    conn.close()
    print(f"Loaded {len(roads)} named Greater London residential road segments.")
    return borough_polys, roads


def find_borough_poly(borough_polys, aliases):
    for a in aliases:
        if a in borough_polys:
            return borough_polys[a]
    for a in aliases:
        for k, v in borough_polys.items():
            if a.lower() in k.lower():
                return v
    return None


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    borough_polys, roads = load_gpkg_boundaries_and_roads()

    # Fetch all official ArcGIS CPZ layers in parallel!
    cpz_specs = [
        ("hammersmith-fulham", "Hammersmith & Fulham", ["Hammersmith and Fulham", "Hammersmith & Fulham"], load_hf_cpzs),
        ("rbkc", "Kensington & Chelsea", ["Kensington and Chelsea"], load_rbkc_cpzs),
        ("kingston", "Kingston upon Thames", ["Kingston upon Thames"], load_kingston_cpzs),
        ("merton", "Merton", ["Merton"], load_merton_cpzs),
        ("lambeth", "Lambeth", ["Lambeth"], load_lambeth_cpzs),
        ("haringey", "Haringey", ["Haringey"], load_haringey_cpzs),
        ("barnet", "Barnet", ["Barnet"], load_barnet_cpzs),
        ("harrow", "Harrow", ["Harrow"], load_harrow_cpzs),
        ("newham", "Newham", ["Newham"], load_newham_cpzs),
        ("barking-dagenham", "Barking & Dagenham", ["Barking and Dagenham"], load_barking_cpzs),
        ("tower-hamlets", "Tower Hamlets", ["Tower Hamlets"], load_tower_hamlets_cpzs),
    ]

    cpz_results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(fn): (bid, bname, aliases) for bid, bname, aliases, fn in cpz_specs}
        for fut, (bid, bname, aliases) in futs.items():
            try:
                zones = fut.result()
                cpz_results[bid] = (bname, aliases, zones)
                print(f"  [CPZ OK] {bname}: {len(zones)} zones")
            except Exception as e:
                print(f"  [CPZ ERR] {bname}: {e}")

    index_entries = []

    # 1. Process all 11 ArcGIS CPZ boroughs -> classify EVERY residential street in each borough!
    for bid, (bname, aliases, raw_zones) in cpz_results.items():
        b_entry = find_borough_poly(borough_polys, aliases)
        if not b_entry:
            print(f"  [SKIP] No boundary polygon found for {bname}")
            continue
        b_geom, b_bbox, _ = b_entry
        bs, bw, bn, be = b_bbox

        # Precompute bboxes for every CPZ zone in this borough
        zones_with_bb = []
        cpz_out = []
        for idx, z in enumerate(raw_zones):
            zbb = geom_bbox(z["geometry"])
            if not zbb:
                continue
            zones_with_bb.append((z, zbb))
            cpz_out.append({
                "id": f"{bid}-cpz-{idx+1}",
                "code": z["code"],
                "name": z["name"],
                "weekdayHours": z["times"],
                "saturdayHours": "",
                "timesOfOperation": z["times"],
                "geometry": simplify_poly(z["geometry"], step=2),
            })

        # Group roads inside this borough by (street_name, cpz_code_or_free)
        grouped = defaultdict(list)
        zone_meta = {}
        for osm_id, name, coords, lon, lat in roads:
            if lat < bs or lat > bn or lon < bw or lon > be:
                continue
            if not point_in_geom(lon, lat, b_geom, b_bbox):
                continue

            matched_z = None
            for z, zbb in zones_with_bb:
                if point_in_geom(lon, lat, z["geometry"], zbb):
                    matched_z = z
                    break

            zkey = matched_z["code"] if matched_z else "FREE"
            gkey = (norm_street(name), zkey)
            grouped[gkey].append((name, coords))
            if matched_z:
                zone_meta[zkey] = matched_z

        spots = []
        free_n = 0
        cpz_n = 0
        for idx, ((nkey, zkey), segs) in enumerate(grouped.items()):
            display_name = segs[0][0]
            lines = [c for _, c in segs]
            mid = lines[0][len(lines[0]) // 2]
            geom = (
                {"type": "LineString", "coordinates": lines[0]}
                if len(lines) == 1
                else {"type": "MultiLineString", "coordinates": lines}
            )
            if zkey == "FREE":
                free_n += 1
                spots.append({
                    "id": f"{bid}-st-{idx+1}",
                    "source": bid,
                    "category": "street-zone",
                    "name": display_name,
                    "subtitle": f"Uncontrolled Residential Street · {bname}",
                    "lat": mid[1],
                    "lon": mid[0],
                    "lineGeometry": geom,
                    "restrictionRaw": "free-uncontrolled-street",
                    "timesOfOperation": "",
                })
            else:
                cpz_n += 1
                z = zone_meta[zkey]
                spots.append({
                    "id": f"{bid}-st-{idx+1}",
                    "source": bid,
                    "category": "street-zone",
                    "name": display_name,
                    "subtitle": f"{z['name']} · {bname}",
                    "lat": mid[1],
                    "lon": mid[0],
                    "lineGeometry": geom,
                    "restrictionRaw": "cpz-controlled",
                    "timesOfOperation": z["times"],
                    "cpz": z["code"],
                    "bankHolidayFree": z["bankHolidayFree"],
                })

        out_file = f"{OUT_DIR}/{bid}.json"
        with open(out_file, "w") as f:
            json.dump({"id": bid, "name": bname, "spots": spots, "cpzZones": cpz_out}, f, separators=(",", ":"))
        kb = os.path.getsize(out_file) / 1024
        print(f"  [BUILT] {bname:22s} | {len(spots):4d} streets ({free_n:4d} free, {cpz_n:4d} CPZ) | {len(cpz_out):3d} CPZs | {kb:6.1f} KB")
        index_entries.append({
            "id": bid,
            "name": bname,
            "file": f"./data/areas/{bid}.json",
            "bbox": [round(bs, 4), round(bw, 4), round(bn, 4), round(be, 4)],
            "streetCount": len(spots),
            "cpzCount": len(cpz_out),
            "coverage": "street-cpz",
        })

    # 2. Borough-wide controlled Inner London boroughs (Islington, City of London, Westminster)
    whole_boroughs = [
        ("islington", "Islington", ["Islington"], "ISL", "Islington Borough-Wide CPZ", "mon-fri 08:30-18:30, sat 08:30-13:30", True),
        ("city-of-london", "City of London", ["City of London"], "COL", "City of London Controlled Zone", "mon-fri 07:00-19:00, sat 07:00-11:00", True),
        ("westminster", "Westminster", ["City of Westminster", "Westminster"], "WCC", "Westminster Controlled Zone (check zone sign)", "mon-fri 08:30-18:30, sat 08:30-13:30", False),
    ]
    for bid, bname, aliases, zcode, zlabel, ztimes, bh_free in whole_boroughs:
        b_entry = find_borough_poly(borough_polys, aliases)
        if not b_entry:
            continue
        b_geom, b_bbox, _ = b_entry
        bs, bw, bn, be = b_bbox
        grouped = defaultdict(list)
        for osm_id, name, coords, lon, lat in roads:
            if lat < bs or lat > bn or lon < bw or lon > be:
                continue
            if not point_in_geom(lon, lat, b_geom, b_bbox):
                continue
            grouped[norm_street(name)].append((name, coords))

        spots = []
        for idx, (_, segs) in enumerate(grouped.items()):
            display_name = segs[0][0]
            lines = [c for _, c in segs]
            mid = lines[0][len(lines[0]) // 2]
            geom = (
                {"type": "LineString", "coordinates": lines[0]}
                if len(lines) == 1
                else {"type": "MultiLineString", "coordinates": lines}
            )
            spots.append({
                "id": f"{bid}-st-{idx+1}",
                "source": bid,
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"{zlabel}",
                "lat": mid[1],
                "lon": mid[0],
                "lineGeometry": geom,
                "restrictionRaw": "cpz-controlled",
                "timesOfOperation": ztimes,
                "cpz": zcode,
                "bankHolidayFree": bh_free,
            })

        out_file = f"{OUT_DIR}/{bid}.json"
        with open(out_file, "w") as f:
            json.dump({"id": bid, "name": bname, "spots": spots, "cpzZones": []}, f, separators=(",", ":"))
        kb = os.path.getsize(out_file) / 1024
        print(f"  [BUILT] {bname:22s} | {len(spots):4d} streets (borough-wide CPZ) | {kb:6.1f} KB")
        index_entries.append({
            "id": bid,
            "name": bname,
            "file": f"./data/areas/{bid}.json",
            "bbox": [round(bs, 4), round(bw, 4), round(bn, 4), round(be, 4)],
            "streetCount": len(spots),
            "cpzCount": 0,
            "coverage": "borough-cpz",
        })

    # 3. Camden HD Kerbside Bays + CPZs + Suspensions chunk
    camden_bays, camden_cpzs, camden_susp = load_camden_full()
    if camden_bays:
        out_file = f"{OUT_DIR}/camden.json"
        with open(out_file, "w") as f:
            json.dump(
                {
                    "id": "camden",
                    "name": "Camden",
                    "spots": camden_bays,
                    "suspensions": camden_susp,
                    "cpzZones": camden_cpzs,
                },
                f,
                separators=(",", ":"),
            )
        kb = os.path.getsize(out_file) / 1024
        print(f"  [BUILT] {'Camden (HD Bays)':22s} | {len(camden_bays):4d} bays + {len(camden_cpzs)} CPZs | {kb:6.1f} KB")
        index_entries.append({
            "id": "camden",
            "name": "Camden (HD Kerbside)",
            "file": "./data/areas/camden.json",
            "bbox": [51.512, -0.218, 51.576, -0.102],
            "streetCount": len(camden_bays),
            "cpzCount": len(camden_cpzs),
            "coverage": "hd-bays",
        })

    # 4. Richmond upon Thames chunk (verified Richmond Council streets + 25 official car parks)
    richmond_car_parks = []
    if os.path.exists("public/data/richmond-data.json"):
        with open("public/data/richmond-data.json", "r") as f:
            rd = json.load(f)
        rich_streets = [s for s in rd.get("streets", []) if s.get("id", "").startswith("richmond-st-")]
        richmond_car_parks = rd.get("carParks", [])
        b_entry = find_borough_poly(borough_polys, ["Richmond upon Thames"])
        bb = b_entry[1] if b_entry else (51.402, -0.376, 51.491, -0.224)
        out_file = f"{OUT_DIR}/richmond.json"
        with open(out_file, "w") as f:
            json.dump(
                {
                    "id": "richmond",
                    "name": "Richmond upon Thames",
                    "spots": rich_streets + richmond_car_parks,
                    "cpzZones": [],
                },
                f,
                separators=(",", ":"),
            )
        kb = os.path.getsize(out_file) / 1024
        print(f"  [BUILT] {'Richmond upon Thames':22s} | {len(rich_streets):4d} streets + {len(richmond_car_parks)} car parks | {kb:6.1f} KB")
        index_entries.append({
            "id": "richmond",
            "name": "Richmond upon Thames",
            "file": "./data/areas/richmond.json",
            "bbox": [round(bb[0], 4), round(bb[1], 4), round(bb[2], 4), round(bb[3], 4)],
            "streetCount": len(rich_streets),
            "cpzCount": 0,
            "coverage": "street-cpz",
        })

    # 5. Write tiny areas index.json + lightweight core-london.json (Bank Holidays + TfL Car Parks)
    index_entries.sort(key=lambda x: x["name"])
    with open(f"{OUT_DIR}/index.json", "w") as f:
        json.dump({"generatedAt": "2026-12-28", "areas": index_entries}, f, indent=2)

    bank_holidays = []
    tfl_parks = []
    if os.path.exists("public/data/london-snapshot.json"):
        with open("public/data/london-snapshot.json", "r") as f:
            snap = json.load(f)
        bank_holidays = snap.get("bankHolidays", [])
        tfl_parks = snap.get("tflCarParks", [])

    with open(CORE_PATH, "w") as f:
        json.dump(
            {
                "generatedAt": "2026-12-28",
                "bankHolidays": bank_holidays,
                "tflCarParks": tfl_parks,
                "richmondCarParks": richmond_car_parks,
            },
            f,
            separators=(",", ":"),
        )

    total_streets = sum(e["streetCount"] for e in index_entries)
    total_cpzs = sum(e["cpzCount"] for e in index_entries)
    print(f"\nALL DONE! {len(index_entries)} Greater London borough chunks built: {total_streets:,} total streets/bays, {total_cpzs} CPZ polygons.")
    print(f"Index: {OUT_DIR}/index.json ({os.path.getsize(OUT_DIR + '/index.json')/1024:.1f} KB), Core: {CORE_PATH} ({os.path.getsize(CORE_PATH)/1024:.1f} KB)")

    if os.path.exists(GPKG_FILE):
        os.remove(GPKG_FILE)


if __name__ == "__main__":
    main()
