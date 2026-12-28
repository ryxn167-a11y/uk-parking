#!/usr/bin/env python3
"""
Builds official street-by-street parking chunks for:
  - London Borough of Ealing (all 63 official CPZ zone web pages + Gunnersbury Park Car Park)
  - London Borough of Hounslow (official 2026 Consolidation Order PDFs parsed via pdftotext)

Outputs:
  - public/data/areas/ealing.json
  - public/data/areas/hounslow.json
  - updates public/data/areas/index.json (upserting ealing & hounslow -> 18 total boroughs)
"""

import html as html_lib
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

OUT_DIR = "public/data/areas"
INDEX_PATH = f"{OUT_DIR}/index.json"
GPKG_ZIP = "/tmp/london.gpkg.zip"
GPKG_FILE = "/tmp/greater-london.gpkg"
PDF_DIR = "/tmp/hounslow_pdfs"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/128.0.0.0 Safari/537.36"

EXCLUDE_HOUNSLOW_SLUGS = (
    "-noi-",
    "speed-limit",
    "loading-areas",
    "loading-places",
    "red-routes",
    "car-parks",
    "taxi-ranks",
    "ambulance",
    "cycle-tracks",
    "bus-lanes",
    "electric-vehicle",
    "police-bays",
    "motorcyles",
    "motorcycles",
)

OUTCODE_RE = re.compile(r"\b(?:W|NW|SW|SE|E|N|EC|WC|UB|TW|HA|KT)\d{1,2}[A-Z]?\b", re.I)


def fetch_bytes(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_text(url, timeout=25):
    return fetch_bytes(url, timeout=timeout).decode("utf-8", errors="replace")


def parse_gpkg_geom(blob):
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
            if x < minx:
                minx = x
            if x > maxx:
                maxx = x
            if y < miny:
                miny = y
            if y > maxy:
                maxy = y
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


def norm_street(name):
    s = html_lib.unescape(name).upper()
    s = re.sub(r"['’`.,]", "", s)
    s = re.sub(r"\bSAINT\b", "ST", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def strip_tags(s):
    txt = re.sub(r"<[^>]+>", " ", s)
    txt = html_lib.unescape(txt).replace("\xa0", " ")
    return re.sub(r"\s+", " ", txt).strip()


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


def load_target_borough_roads():
    ensure_gpkg()
    conn = sqlite3.connect(GPKG_FILE)
    cur = conn.cursor()

    admin_rows = cur.execute(
        "SELECT name, geom FROM gis_osm_adminareas_a_free WHERE name IS NOT NULL"
    ).fetchall()
    borough_polys = {}
    for name, blob in admin_rows:
        key = name.replace("London Borough of ", "").replace("Royal Borough of ", "").strip()
        if key not in ("Ealing", "Hounslow"):
            continue
        g = parse_gpkg_geom(blob)
        if not g or g["type"] not in ("Polygon", "MultiPolygon"):
            continue
        bb = geom_bbox(g)
        if not bb:
            continue
        area = (bb[2] - bb[0]) * (bb[3] - bb[1])
        if key not in borough_polys or area > borough_polys[key][2]:
            borough_polys[key] = (g, bb, area)

    print("Loaded boundaries:", {k: [round(x, 4) for x in v[1]] for k, v in borough_polys.items()})

    # Overall bbox covering both Ealing & Hounslow
    min_s = min(v[1][0] for v in borough_polys.values())
    min_w = min(v[1][1] for v in borough_polys.values())
    max_n = max(v[1][2] for v in borough_polys.values())
    max_e = max(v[1][3] for v in borough_polys.values())

    road_rows = cur.execute(
        "SELECT osm_id, name, geom FROM gis_osm_roads_free "
        "WHERE fclass IN ('residential', 'unclassified', 'living_street', 'tertiary') "
        "AND name IS NOT NULL AND name != ''"
    ).fetchall()

    roads_by_borough = {"Ealing": [], "Hounslow": []}
    for osm_id, name, blob in road_rows:
        g = parse_gpkg_geom(blob)
        if not g or g["type"] != "LineString" or len(g["coordinates"]) < 2:
            continue
        coords = simplify_line(g["coordinates"])
        mid = coords[len(coords) // 2]
        lon, lat = mid[0], mid[1]
        if lat < min_s or lat > max_n or lon < min_w or lon > max_e:
            continue
        for bname, (bg, bbb, _) in borough_polys.items():
            if point_in_geom(lon, lat, bg, bbb):
                roads_by_borough[bname].append((osm_id, name, coords, lon, lat))
                break

    conn.close()
    for bname, lst in roads_by_borough.items():
        print(f"  {bname}: {len(lst)} residential road segments")
    return borough_polys, roads_by_borough


# ==============================================================================
# EALING SCRAPER (63 official CPZ pages)
# ==============================================================================

def clean_ealing_street_entry(raw_text):
    t = strip_tags(raw_text)
    if not t:
        return None
    # Strip parenthetical number ranges / notes
    t = re.sub(r"\([^)]*$", "", t)
    t = re.sub(r"\([^)]*\)", "", t)
    # Extract postcode outcode hint if present before stripping
    outcodes = [m.upper() for m in OUTCODE_RE.findall(t)]
    # Remove comma-trailing postcode/notes
    t = re.split(r",", t)[0]
    t = OUTCODE_RE.sub("", t)
    t = re.sub(r"\b(?:odd|even|numbers|nos|part|only|and|both|sides|north|south|east|west)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" -–:,.")
    if len(t) < 3:
        return None
    return norm_street(t), set(outcodes)


def extract_ealing_zone_hours(op_text, target_code):
    """For multi-zone pages like 'Monday to Friday from 9am to10am ... in Zone F Monday to Friday ... in Zone G'."""
    op_clean = op_text.replace("For all other restrictions", "|STOP|").split("|STOP|")[0].strip()
    op_clean = re.sub(r"\bto(\d)", r"to \1", op_clean, flags=re.I)
    # Check if text contains "in Zone(s) ..." clauses
    if re.search(r"\bin\s+zones?\s+[A-Z0-9]+", op_clean, re.I):
        chunks = re.findall(
            r"((?:monday|mon|tuesday|tue|wednesday|wed|thursday|thu|friday|fri|saturday|sat|sunday|sun).*?in\s+zones?\s+[A-Z0-9]+(?:\s+and\s+[A-Z0-9]+)?)",
            op_clean,
            re.I,
        )
        matched = []
        for ch in chunks:
            m_z = re.search(r"in\s+zones?\s+([A-Z0-9]+(?:\s+and\s+[A-Z0-9]+)?)$", ch, re.I)
            if not m_z:
                continue
            codes = re.findall(r"[A-Z0-9]+", m_z.group(1).upper())
            if target_code.upper() in codes:
                matched.append(re.sub(r"\s+in\s+zones?\s+.*$", "", ch, flags=re.I).strip(" .;,"))
        if matched:
            return ", ".join(matched)
    # Single-zone cleanup
    op_clean = re.sub(r"\s*\.?\s*please check.*$", "", op_clean, flags=re.I).strip(" .;,")
    op_clean = re.sub(r"\s+Northside on weekends.*$", "", op_clean, flags=re.I).strip(" .;,")
    op_clean = re.sub(r"\s+Saturday and Sunday from 11am to 2pm for Littlejohn Road only.*$", "", op_clean, flags=re.I).strip(" .;,")
    op_clean = re.sub(r"\s+Monday to Sunday from 9am to 5pm Church Road,\s*W7 and Oakley Close only.*$", "", op_clean, flags=re.I).strip(" .;,")
    return op_clean


def build_ealing(borough_polys, ealing_roads):
    print("\n=== Building Ealing (63 official CPZ zone pages) ===")
    idx_html = fetch_text("https://www.ealing.gov.uk/info/201333/controlled_parking_zone_cpz")
    zone_urls = sorted(
        set(re.findall(r"https://www\.ealing\.gov\.uk/info/201333/controlled_parking_zone_cpz/\d+/[a-z0-9_]+", idx_html))
    )
    print(f"Found {len(zone_urls)} Ealing CPZ pages.")

    def fetch_zone_page(url):
        try:
            h = fetch_text(url, timeout=20)
            return (url, h)
        except Exception as e:
            print(f"  [ERR] Ealing {url.split('/')[-1]}: {e}")
            return (url, None)

    pages = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(fetch_zone_page, zone_urls):
            if res[1]:
                pages.append(res)
    print(f"Fetched {len(pages)}/{len(zone_urls)} Ealing zone pages.")

    # street_norm -> list of {code, name, hours, outcodes}
    street_map = defaultdict(list)
    zones_parsed = 0
    for url, h in pages:
        slug = url.split("/")[-1]
        m_title = re.search(r"<h1[^>]*>(.*?)</h1>", h, re.S | re.I)
        page_title = strip_tags(m_title.group(1)) if m_title else slug.replace("_", " ").title()
        # Default code from slug e.g. zone_gp_gunnersbury_park -> GP
        m_code = re.match(r"zones?_([a-z0-9]+)_", slug, re.I)
        default_code = m_code.group(1).upper() if m_code else "CPZ"

        m_op = re.search(r"Operating days and hours(.*?)(?:Zone map|<h[23][^>]*>\s*List)", h, re.S | re.I)
        op_raw = strip_tags(m_op.group(1)) if m_op else ""

        m_st = re.search(
            r"List of streets affected in this zone(.*?)(?:<h3[^>]*>\s*Share\b|class=\"[^\"]*\bshare\b|</main>|<aside|class=\"page-comments|class=\"feedback|Was this page useful)",
            h,
            re.S | re.I,
        )
        if not m_st:
            continue
        st_html = m_st.group(1)

        # Check strictly for multi-zone <h3>Zone X</h3> sub-sections (ignoring non-zone headings)
        sub_matches = [
            sm
            for sm in re.finditer(r"<h3[^>]*>(.*?)</h3>", st_html, re.S | re.I)
            if re.search(r"^\s*Zones?\s+[A-Z0-9]+\b", strip_tags(sm.group(1)), re.I)
        ]
        sections = []
        if sub_matches:
            # Capture any street list before the first Zone <h3> if present
            preamble = st_html[: sub_matches[0].start()]
            if re.search(r"<li[^>]*>", preamble, re.I):
                sections.append((default_code, page_title, preamble))
            for i, sm in enumerate(sub_matches):
                heading = strip_tags(sm.group(1))
                end_pos = sub_matches[i + 1].start() if i + 1 < len(sub_matches) else len(st_html)
                block = st_html[sm.end() : end_pos]
                mc = re.search(r"Zones?\s+([A-Z0-9]+)", heading, re.I)
                zcode = mc.group(1).upper() if mc else default_code
                sections.append((zcode, heading, block))
        else:
            sections.append((default_code, page_title, st_html))

        for zcode, zlabel, block in sections:
            hours = extract_ealing_zone_hours(op_raw, zcode)
            if not hours:
                hours = "Monday to Friday 9am to 10am and 3pm to 4pm"
            clean_label = zlabel if zlabel.lower().startswith("zone") else f"Zone {zcode} {zlabel}"
            lis = re.findall(r"<li[^>]*>(.*?)</li>", block, re.S | re.I)
            added = 0
            for li in lis:
                parsed = clean_ealing_street_entry(li)
                if not parsed:
                    continue
                skey, outcodes = parsed
                street_map[skey].append({
                    "code": f"EA-{zcode}",
                    "name": f"Ealing {clean_label}",
                    "hours": hours,
                    "outcodes": outcodes,
                })
                added += 1
            if added > 0:
                zones_parsed += 1
            else:
                print(f"  [WARN] Ealing 0 streets parsed: {slug} ({zcode})")

    print(f"Parsed {zones_parsed} Ealing zones covering {len(street_map)} unique street names.")

    # Group OSM segments inside Ealing by normalized street name
    grouped = defaultdict(list)
    for osm_id, name, coords, lon, lat in ealing_roads:
        grouped[norm_street(name)].append((name, coords, lon, lat))

    # Compute zone centroids from unique-match streets so multi-match names pick closest zone!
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
    free_n = 0
    cpz_n = 0
    for idx, (skey, segs) in enumerate(grouped.items()):
        display_name = segs[0][0]
        lines = [c for _, c, _, _ in segs]
        mid_lon, mid_lat = lines[0][len(lines[0]) // 2]
        geom = (
            {"type": "LineString", "coordinates": lines[0]}
            if len(lines) == 1
            else {"type": "MultiLineString", "coordinates": lines}
        )
        cands = street_map.get(skey)
        if not cands:
            free_n += 1
            spots.append({
                "id": f"ealing-st-{idx+1}",
                "source": "ealing",
                "category": "street-zone",
                "name": display_name,
                "subtitle": "Uncontrolled Residential Street · Ealing",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "free-uncontrolled-street",
                "timesOfOperation": "",
            })
        else:
            # Pick candidate whose zone centroid is closest to this road segment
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
            cpz_n += 1
            street_hours = best["hours"]
            if best["code"] == "EA-PC" and skey == "LITTLEJOHN ROAD":
                street_hours = "Monday to Sunday from 11am to 2pm"
            elif best["code"] == "EA-H2" and skey in ("CHURCH ROAD", "OAKLEY CLOSE"):
                street_hours = "Monday to Sunday from 9am to 5pm"
            spots.append({
                "id": f"ealing-st-{idx+1}",
                "source": "ealing",
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"{best['name']} · Ealing",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "cpz-controlled",
                "timesOfOperation": street_hours,
                "cpz": best["code"],
                "bankHolidayFree": True,
            })

    # Add Gunnersbury Park Car Park
    spots.append({
        "id": "ealing-cp-gunnersbury-park",
        "source": "ealing",
        "category": "car-park",
        "name": "Gunnersbury Park Car Park",
        "subtitle": "Park Car Park · Popes Lane, W3 8LQ",
        "lat": 51.4981,
        "lon": -0.2908,
        "restrictionRaw": "off-street car park",
        "timesOfOperation": "Daily 07:00-dusk",
        "postcode": "W3 8LQ",
        "fee": "yes",
        "tariff": "Free for up to 30 mins (registration required), then £1/hr. Blue Badge free after registering.",
    })

    bs, bw, bn, be = borough_polys["Ealing"][1]
    out_file = f"{OUT_DIR}/ealing.json"
    with open(out_file, "w") as f:
        json.dump({"id": "ealing", "name": "Ealing", "spots": spots, "cpzZones": []}, f, separators=(",", ":"))
    kb = os.path.getsize(out_file) / 1024
    print(f"[BUILT] Ealing | {len(spots)} spots ({free_n} free streets, {cpz_n} CPZ streets, 1 car park) | {kb:.1f} KB")
    return {
        "id": "ealing",
        "name": "Ealing",
        "file": "./data/areas/ealing.json",
        "bbox": [round(bs, 4), round(bw, 4), round(bn, 4), round(be, 4)],
        "streetCount": len(spots),
        "cpzCount": 0,
        "coverage": "street-cpz",
    }


# ==============================================================================
# HOUNSLOW SCRAPER (~65 official 2026 Consolidation Order PDFs via pdftotext)
# ==============================================================================

def slug_to_name_and_code(slug):
    # e.g. gunnersbury-estate-consolidation-nom-tmo-p004-26-20 -> ("Gunnersbury Estate", "GE")
    base = re.sub(r"-consolidation.*$", "", slug, flags=re.I)
    name = " ".join(w.capitalize() for w in base.split("-"))
    words = [w for w in base.split("-") if w not in ("and", "of", "the", "order", "area", "cpz")]
    if len(words) == 1:
        code = words[0][:3].upper()
    else:
        code = "".join(w[0].upper() for w in words[:3])
    return name, code


def _to_24h(time_str):
    t = re.sub(r"\s+", "", time_str.lower()).replace(",", ":").replace(".", ":")
    if t in ("noon", "midday"):
        return "12:00"
    if t == "midnight":
        return "00:00"
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?(am|pm)$", t)
    if not m:
        return None
    hh = int(m.group(1))
    mm = int(m.group(2) or "0")
    ap = m.group(3)
    if ap == "am":
        if hh == 12:
            hh = 0
    else:
        if hh != 12:
            hh += 12
    return f"{hh:02d}:{mm:02d}"


def _norm_day_label(day_raw):
    d = re.sub(r"\s+", " ", day_raw.lower()).strip(" ,;-")
    d = re.sub(r"['’]s\b", "", d)
    d = re.sub(r"\b(mondays?|mon)\b", "Mon", d)
    d = re.sub(r"\b(tuesdays?|tue)\b", "Tue", d)
    d = re.sub(r"\b(wednesdays?|wed)\b", "Wed", d)
    d = re.sub(r"\b(thursdays?|thu)\b", "Thu", d)
    d = re.sub(r"\b(fridays?|fri)\b", "Fri", d)
    d = re.sub(r"\b(saturdays?|sat)\b", "Sat", d)
    d = re.sub(r"\b(sundays?|sun)\b", "Sun", d)
    d = re.sub(r"\s+to\s+", "-", d)
    d = re.sub(r"\s+and\s+", "-", d)
    d = re.sub(r"\s*-\s*", "-", d)
    return d.strip(" ,;-")


def normalize_hounslow_hours(raw):
    s = re.sub(r"\s+", " ", raw).strip(" .;,:")
    s = s.replace("“", '"').replace("”", '"').replace("’", "'").replace("–", "-").replace("—", "-")
    bh_free = bool(re.search(r"except|excluding|not being a (?:bank or a )?public holiday", s, re.I))

    # Strip trailing statutory/stay qualifiers
    s = re.sub(r"\b(?:except|excluding|any such day|maximum stay|no return|match day|1 2 3|No\. of Designated)\b.*$", "", s, flags=re.I).strip(" .;,")
    if re.search(r"at any time|24\s*/\s*7", s, re.I):
        return "Mon-Sun 00:00-24:00", False

    # Normalise typos/colloquialisms
    s = re.sub(r"\(noon\)|\(midday\)", "", s, flags=re.I)
    s = re.sub(r"(\d)[,.](\d{2})\s*(am|pm)", r"\1:\2\3", s, flags=re.I)
    s = re.sub(r"\bthroughout the week\b", "Monday to Sunday", s, flags=re.I)
    s = re.sub(r"\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*['’]?s\b", r"\1", s, flags=re.I)
    s = re.sub(r"\b(?:mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?)\b",
               lambda m: m.group(0)[:3].capitalize(), s, flags=re.I)
    s = re.sub(r"\binclusive\b", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" .;,")

    day_pat = r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:\s+(?:to|and)\s+(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)|\s*-\s*(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun))?)"
    time_tok = r"(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|midday|midnight)"
    pair_pat = re.compile(rf"({time_tok})\s*(?:and|to|-)\s*({time_tok})", re.I)

    # Walk day clauses: each "<time pairs...> <day_pat>"
    clauses = []
    pos = 0
    for dm in re.finditer(day_pat, s, re.I):
        prefix = s[pos : dm.start()]
        day_lbl = _norm_day_label(dm.group(0))
        pairs = []
        for pm in pair_pat.finditer(prefix):
            a = _to_24h(pm.group(1))
            b = _to_24h(pm.group(2))
            if a and b:
                if b == "00:00" and a != "00:00":
                    b = "24:00"
                pairs.append(f"{a}-{b}")
        if pairs:
            clauses.append(f"{day_lbl} {', '.join(pairs)}")
            pos = dm.end()

    if clauses:
        return "; ".join(clauses), bh_free

    return "", True


def parse_hounslow_pdf_text(txt, slug, known_hounslow_roads):
    # Official Permit Identifier e.g. "with the Permit Identifier GE"
    m_pid = re.search(r"Permit Identifier\s+([A-Z0-9]{1,5})\b", txt)
    official_pid = m_pid.group(1).upper() if m_pid else ""

    # Skip boilerplate Notice of Making preamble if order body / Schedules exist
    body_start = 0
    m_sched1 = re.search(r"(?m)^\s*SCHEDULE\s+1\b", txt)
    if m_sched1:
        body_start = m_sched1.start()
    else:
        m_order = re.search(r"THE LONDON BOROUGH OF HOUNSLOW\s*\(PARKING PLACES\)", txt, re.I)
        if m_order:
            body_start = m_order.start()

    body = txt[body_start:]

    # 1. Extract permitted hours from Schedules 7, 4, 3, 2, 1 (preferring resident bays Sch 7/3/4)
    ph_re = re.compile(
        r"permitted hours[”\"']?\s+means\s+(.{15,360}?)(?=\s+1\s+2\s+3\b|\s+No\.\s+of\s+Designated|\s+Designated\s+parking|\.\s+[A-Z]|\n\s*\n|\Z)",
        re.I | re.S,
    )
    extracted_hours = ""
    bh_free = True
    for sched_num in ("7", "4", "3", "2", "1", "8"):
        m_sh = re.search(rf"(?m)^\s*SCHEDULE\s+{sched_num}\b(.*?)(?:No items|\b1\.\s+2\.|Designated parking place|\Z)", body, re.S)
        if not m_sh:
            continue
        hdr = m_sh.group(1)[:900]
        # Skip empty schedules ("No items")
        after_hdr = body[m_sh.start() : m_sh.start() + 900]
        if re.search(r"\bNo items\b", after_hdr, re.I) and sched_num != "1":
            continue
        # Look for "permitted hours means ..." sentence (allowing dots in 9.30am)
        m_ph = ph_re.search(hdr)
        if m_ph:
            h, bh = normalize_hounslow_hours(m_ph.group(1))
            if h:
                extracted_hours, bh_free = h, bh
                break
        # Look for direct line "Mon-Fri 9am-11am ..."
        m_dir = re.search(r"((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[^\n]+(?:\n[^\n]{0,100})?)", hdr, re.I)
        if m_dir:
            h, bh = normalize_hounslow_hours(m_dir.group(1))
            if h:
                extracted_hours, bh_free = h, bh
                break

    if not extracted_hours:
        # Fallback: scan entire body for first permitted-hours sentence
        for m_ph in ph_re.finditer(body):
            h, bh = normalize_hounslow_hours(m_ph.group(1))
            if h:
                extracted_hours, bh_free = h, bh
                break

    # 2. Extract controlled street list from SCHEDULE 8 / 9 / 10 (business/resident definition streets)
    matched_streets = set()
    for sched_label in (r'definition of [“"\']?resident', r'definition of [“"\']?business'):
        for m_s in re.finditer(sched_label, body, re.I):
            block = body[m_s.end() : m_s.end() + 28000]
            # Skip Table of Contents or amendment-order summary paragraphs
            head_peek = block[:350]
            if re.search(r"Schedule\s+(?:9|10|11|12)\s*[–—-]", head_peek, re.I):
                continue
            if re.search(r"\bb\.\s+Streets or parts of streets\b", head_peek, re.I):
                continue
            # Stop at next SCHEDULE heading / amendment tail / signature / explanatory note
            m_next = re.search(
                r"(?m)^\s*SCHEDULE\s+\d+\b|EXPLANATORY NOTE|^\s*Dated this\b|^\s*\d+\.\s+Schedule\s+\d+\s+of\s+the\s+Parent",
                block,
            )
            if m_next:
                block = block[: m_next.start()]
            if len(block.strip()) < 20:
                continue

            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line or len(line) < 4:
                    continue
                if re.search(r"Permit Identifier|^Zone\s+|^Page\s+\d+\s+of\s+\d+|definition of", line, re.I):
                    continue
                # Strip leading list index e.g. "1. " or "24) "
                line = re.sub(r"^\d+[.)]\s+", "", line)
                # Try both primary prefix and comma-separated clauses (e.g. "No. 8-52 Adelaide Terrace, Great West Road, Brentford")
                parts = re.split(r",|–|—|\s+-\s+|\(", line)
                for part in parts[:3]:
                    p = part.strip()
                    p = re.sub(r"^\s*Nos?\.?\s*[\d\-–—,\s]+(?:and\s+\d+\s+)?", "", p, flags=re.I)
                    p = OUTCODE_RE.sub("", p)
                    p = re.split(
                        r"\s+(?:the\s+(?:north|south|east|west)|between\b|including\b|Nos?\.?\b|both\s+sides|outside\b|adjacent\b|from\s+a\s+point|from\s+the\b|opposite\b|all\s+properties|part\s+only)",
                        p,
                        maxsplit=1,
                        flags=re.I,
                    )[0]
                    p = p.strip(" .;,:-–—'\"“”")
                    if len(p) < 4 or len(p) > 65:
                        continue
                    cand = norm_street(p)
                    if cand in known_hounslow_roads:
                        matched_streets.add(cand)

    # Fallback: if Sch 8/9/10 gave < 2 streets, match known Hounslow road names inside active Schedule 1-8 bay tables
    if len(matched_streets) < 2:
        m_end_sched = re.search(r"(?m)^\s*SCHEDULE\s+(?:9|10|11)\b|EXPLANATORY NOTE", body)
        bay_body = body[: m_end_sched.start()] if m_end_sched else body
        bay_upper = " " + re.sub(r"[^A-Z0-9\s]", " ", bay_body.upper()) + " "
        bay_upper = re.sub(r"\s+", " ", bay_upper)
        for s_norm in known_hounslow_roads:
            if len(s_norm) < 6:
                continue
            # Require whole phrase match followed by side/junction wording
            if f" {s_norm} " in bay_upper:
                # Double-check not just generic civic mention
                if s_norm == "BATH ROAD" and "HOUNSLOW HOUSE" in slug.upper():
                    continue
                if re.search(rf"\b{re.escape(s_norm)}\b\s*(?:,?\s*(?:the\s+(?:north|south|east|west)|both sides|from a point|outside|adjacent))", bay_body, re.I):
                    matched_streets.add(s_norm)

    # Never falsely attach boilerplate "Bath Road" unless this order actually IS Bath Road or schedules explicitly cite it as a parking place
    if "BATH ROAD" in matched_streets and "bath-road" not in slug.lower():
        if not re.search(r"Bath Road,\s*(?:the\s+(?:north|south|east|west)|both sides)", body, re.I):
            matched_streets.discard("BATH ROAD")

    return extracted_hours, bh_free, matched_streets, official_pid


def build_hounslow(borough_polys, hounslow_roads):
    print("\n=== Building Hounslow (official 2026 Consolidation Order PDFs) ===")
    notices_html = fetch_text("https://www.hounslow.gov.uk/roads-streets/traffic-notices")
    all_links = sorted(set(re.findall(r'https://www\.hounslow\.gov\.uk/downloads/file/\d+/[^"\s<>]+', notices_html)))
    cpz_urls = [
        u for u in all_links
        if "consolidation" in u.lower() and not any(ex in u.lower() for ex in EXCLUDE_HOUNSLOW_SLUGS)
    ]
    print(f"Found {len(cpz_urls)} Hounslow CPZ consolidation order PDFs.")

    os.makedirs(PDF_DIR, exist_ok=True)
    known_road_names = {norm_street(name) for _, name, _, _, _ in hounslow_roads}

    def download_and_extract(url):
        slug = url.split("/")[-1]
        pdf_path = os.path.join(PDF_DIR, f"{slug}.pdf")
        txt_path = os.path.join(PDF_DIR, f"{slug}.txt")
        try:
            if not os.path.exists(pdf_path):
                data = fetch_bytes(url, timeout=30)
                if not data.startswith(b"%PDF"):
                    return (slug, None)
                with open(pdf_path, "wb") as f:
                    f.write(data)
            if not os.path.exists(txt_path):
                subprocess.run(["pdftotext", "-layout", pdf_path, txt_path], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            txt = open(txt_path, encoding="utf-8", errors="replace").read()
            return (slug, txt)
        except Exception as e:
            print(f"  [ERR] Hounslow {slug}: {e}")
            return (slug, None)

    extracted = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(download_and_extract, cpz_urls):
            if res[1]:
                extracted.append(res)
    print(f"Converted {len(extracted)}/{len(cpz_urls)} Hounslow PDFs via pdftotext.")

    street_map = defaultdict(list)
    parsed_orders = 0
    for slug, txt in extracted:
        hours, bh_free, streets, official_pid = parse_hounslow_pdf_text(txt, slug, known_road_names)
        if not streets:
            print(f"  [WARN] Hounslow 0 streets parsed: {slug} (pid={official_pid or 'none'})")
            continue
        zname, fallback_code = slug_to_name_and_code(slug)
        zcode = official_pid or fallback_code
        if not hours:
            hours = "Mon-Fri 09:00-17:30"
        parsed_orders += 1
        for s_norm in streets:
            street_map[s_norm].append({
                "code": f"HO-{zcode}",
                "name": f"Hounslow {zname} CPZ",
                "hours": hours,
                "bankHolidayFree": bh_free,
            })

    print(f"Parsed {parsed_orders}/{len(extracted)} Hounslow CPZ orders covering {len(street_map)} controlled street names.")

    # Group OSM segments inside Hounslow by normalized street name
    grouped = defaultdict(list)
    for osm_id, name, coords, lon, lat in hounslow_roads:
        grouped[norm_street(name)].append((name, coords, lon, lat))

    # Centroids for disambiguating same street names across opposite sides of Hounslow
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
    free_n = 0
    cpz_n = 0
    for idx, (skey, segs) in enumerate(grouped.items()):
        display_name = segs[0][0]
        lines = [c for _, c, _, _ in segs]
        mid_lon, mid_lat = lines[0][len(lines[0]) // 2]
        geom = (
            {"type": "LineString", "coordinates": lines[0]}
            if len(lines) == 1
            else {"type": "MultiLineString", "coordinates": lines}
        )
        cands = street_map.get(skey)
        if not cands:
            free_n += 1
            spots.append({
                "id": f"hounslow-st-{idx+1}",
                "source": "hounslow",
                "category": "street-zone",
                "name": display_name,
                "subtitle": "Uncontrolled Residential Street · Hounslow",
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
            cpz_n += 1
            spots.append({
                "id": f"hounslow-st-{idx+1}",
                "source": "hounslow",
                "category": "street-zone",
                "name": display_name,
                "subtitle": f"{best['name']} · Hounslow",
                "lat": mid_lat,
                "lon": mid_lon,
                "lineGeometry": geom,
                "restrictionRaw": "cpz-controlled",
                "timesOfOperation": best["hours"],
                "cpz": best["code"],
                "bankHolidayFree": best["bankHolidayFree"],
            })

    bs, bw, bn, be = borough_polys["Hounslow"][1]
    out_file = f"{OUT_DIR}/hounslow.json"
    with open(out_file, "w") as f:
        json.dump({"id": "hounslow", "name": "Hounslow", "spots": spots, "cpzZones": []}, f, separators=(",", ":"))
    kb = os.path.getsize(out_file) / 1024
    print(f"[BUILT] Hounslow | {len(spots)} spots ({free_n} free streets, {cpz_n} CPZ streets) | {kb:.1f} KB")
    return {
        "id": "hounslow",
        "name": "Hounslow",
        "file": "./data/areas/hounslow.json",
        "bbox": [round(bs, 4), round(bw, 4), round(bn, 4), round(be, 4)],
        "streetCount": len(spots),
        "cpzCount": 0,
        "coverage": "street-cpz",
    }


def upsert_index(new_entries):
    with open(INDEX_PATH, "r") as f:
        data = json.load(f)
    by_id = {a["id"]: a for a in data.get("areas", [])}
    for e in new_entries:
        by_id[e["id"]] = e
    merged = sorted(by_id.values(), key=lambda x: x["name"])
    with open(INDEX_PATH, "w") as f:
        json.dump({"generatedAt": "2026-12-28", "areas": merged}, f, indent=2)
    print(f"\nUpdated {INDEX_PATH}: {len(merged)} Greater London borough chunks total.")


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    borough_polys, roads_by_borough = load_target_borough_roads()
    ealing_meta = build_ealing(borough_polys, roads_by_borough["Ealing"])
    hounslow_meta = build_hounslow(borough_polys, roads_by_borough["Hounslow"])
    upsert_index([ealing_meta, hounslow_meta])

    # Cleanup temp files unless KEEP_TMP=1
    if os.environ.get("KEEP_TMP") != "1":
        if os.path.exists(GPKG_FILE):
            os.remove(GPKG_FILE)
        if os.path.exists(PDF_DIR):
            shutil.rmtree(PDF_DIR, ignore_errors=True)
        if os.path.exists("/tmp/hounslow_sample"):
            shutil.rmtree("/tmp/hounslow_sample", ignore_errors=True)


if __name__ == "__main__":
    main()
