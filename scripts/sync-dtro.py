#!/usr/bin/env python3
"""
Whole-UK DfT Digital Traffic Regulation Orders (D-TRO) ingestion & spatial tiler.

Matches DfT D-TRO Production OpenAPI v1.7.1 & Data Model schemas v3.5.x / v4.0.0 / v5.0.0
using Python 3 stdlib only (zero external pip dependencies).

Usage:
  # Bulk download all published D-TROs from DfT (requires DTRO_API_KEY & DTRO_API_SECRET):
  python3 scripts/sync-dtro.py --mode all

  # Filtered search across kerbside parking regulationTypes:
  python3 scripts/sync-dtro.py --mode search

  # Offline mode (for local testing or downloaded DfT archives/directories):
  python3 scripts/sync-dtro.py --input /path/to/dtros --output-dir public/data/dtro
"""

from __future__ import annotations

import argparse
import base64
import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

csv.field_size_limit(sys.maxsize)

DEFAULT_BASE_URL = "https://dtro.dft.gov.uk/v1"
DEFAULT_OUTPUT_DIR = "public/data/dtro"
MAX_TILE_SPOTS = 1800
MAX_TILE_BYTES = 1_000_000

PARKING_SEARCH_TYPES = [
    "kerbsidePermitParkingPlace",
    "kerbsidePermitParkingArea",
    "kerbsidePaymentParkingPlace",
    "kerbsideLimitedWaiting",
    "kerbsideParkingPlace",
    "kerbsideDisabledBadgeHoldersOnly",
    "kerbsideLoadingBay",
    "kerbsideLoadingPlace",
    "kerbsideLoadingBayPassengerSetDownPermitted",
    "kerbsideLoadingBayPassengerSetDownProhibited",
    "kerbsideLoadingPlacePassengerSetDownPermitted",
    "kerbsideLoadingPlacePassengerSetDownProhibited",
    "kerbsideMotorcycleParkingPlace",
    "kerbsideNoWaiting",
    "kerbsideNoStopping",
    "kerbsideSingleRedLines",
    "kerbsideDoubleRedLines",
    "kerbsideRedRouteClearway",
    "kerbsideUrbanClearway",
    "kerbsideRuralClearway",
    "kerbsideSchoolKeepClearYellowZigZagMandatory",
    "kerbsideControlledParkingZone",
    "kerbsideRestrictedParkingZone",
    "miscSuspensionOfParkingRestriction",
    "miscBaySuspension",
    "miscTemporaryParkingRestriction",
]

NO_WAITING_TYPES = {
    "kerbsideNoWaiting",
    "kerbsideNoStopping",
    "kerbsideSingleRedLines",
    "kerbsideDoubleRedLines",
    "kerbsideRedRouteClearway",
    "kerbsideUrbanClearway",
    "kerbsideRuralClearway",
    "kerbsideSchoolKeepClearYellowZigZagMandatory",
}

SUSPENSION_TYPES = {
    "miscSuspensionOfParkingRestriction",
    "miscBaySuspension",
    "miscTemporaryParkingRestriction",
}

CPZ_TYPES = {
    "kerbsideControlledParkingZone",
    "kerbsideRestrictedParkingZone",
}

DAY_ORDER = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_SHORT = {
    "monday": "Mon",
    "tuesday": "Tue",
    "wednesday": "Wed",
    "thursday": "Thu",
    "friday": "Fri",
    "saturday": "Sat",
    "sunday": "Sun",
}

REGULATION_LABELS: dict[str, tuple[str, str, str]] = {
    # regulationType -> (category, restrictionRaw, humanLabel)
    "kerbsidePermitParkingPlace": ("on-street", "Permit Holders Only", "Permit Holders Only"),
    "kerbsidePermitParkingArea": ("on-street", "Permit Holders Only", "Permit Parking Area"),
    "kerbsidePaymentParkingPlace": ("on-street", "Paid-for Parking", "Paid-for Parking"),
    "kerbsideLimitedWaiting": ("on-street", "Limited Waiting", "Limited Waiting"),
    "kerbsideParkingPlace": ("on-street", "Free Parking Bay", "Parking Bay"),
    "kerbsideDisabledBadgeHoldersOnly": ("disabled", "Disabled Badge Holders Only", "Disabled Badge Bay"),
    "kerbsideLoadingBay": ("loading", "Loading Bay", "Loading Bay"),
    "kerbsideLoadingPlace": ("loading", "Loading Bay", "Loading Place"),
    "kerbsideLoadingBayPassengerSetDownPermitted": ("loading", "Loading Bay", "Loading Bay"),
    "kerbsideLoadingBayPassengerSetDownProhibited": ("loading", "Loading Bay", "Loading Bay"),
    "kerbsideLoadingPlacePassengerSetDownPermitted": ("loading", "Loading Bay", "Loading Place"),
    "kerbsideLoadingPlacePassengerSetDownProhibited": ("loading", "Loading Bay", "Loading Place"),
    "kerbsideMotorcycleParkingPlace": ("motorcycle", "Solo Motorcycle Bay", "Motorcycle Bay"),
    "kerbsideNoWaiting": ("on-street", "No Waiting (D-TRO)", "No Waiting"),
    "kerbsideNoStopping": ("on-street", "No Stopping (D-TRO)", "No Stopping"),
    "kerbsideSingleRedLines": ("on-street", "No Stopping (D-TRO)", "Single Red Line"),
    "kerbsideDoubleRedLines": ("on-street", "No Stopping (D-TRO)", "Double Red Line"),
    "kerbsideRedRouteClearway": ("on-street", "No Stopping (D-TRO)", "Red Route Clearway"),
    "kerbsideUrbanClearway": ("on-street", "No Stopping (D-TRO)", "Urban Clearway"),
    "kerbsideRuralClearway": ("on-street", "No Stopping (D-TRO)", "Rural Clearway"),
    "kerbsideSchoolKeepClearYellowZigZagMandatory": ("on-street", "No Stopping (D-TRO)", "School Keep Clear"),
    "miscSuspensionOfParkingRestriction": ("suspended", "Suspended (D-TRO)", "Parking Suspension"),
    "miscBaySuspension": ("suspended", "Suspended (D-TRO)", "Bay Suspension"),
    "miscTemporaryParkingRestriction": ("suspended", "Suspended (D-TRO)", "Temporary Restriction"),
}


# ---------------------------------------------------------------------------
# OSGB36 (EPSG:27700) -> WGS84 (EPSG:4326) conversion (pure stdlib)
# Airy 1830 Transverse Mercator inverse + 7-parameter Helmert transform
# ---------------------------------------------------------------------------

def _helmert_osgb36_to_wgs84(lat_rad: float, lon_rad: float) -> tuple[float, float]:
    # Airy 1830 ellipsoid
    a_1, b_1 = 6377563.396, 6356256.909
    e2_1 = 1.0 - (b_1 * b_1) / (a_1 * a_1)
    sin_lat = math.sin(lat_rad)
    cos_lat = math.cos(lat_rad)
    nu_1 = a_1 / math.sqrt(1.0 - e2_1 * sin_lat * sin_lat)

    x_1 = nu_1 * cos_lat * math.cos(lon_rad)
    y_1 = nu_1 * cos_lat * math.sin(lon_rad)
    z_1 = (1.0 - e2_1) * nu_1 * sin_lat

    # Helmert transform OSGB36 -> WGS84 (Ordnance Survey standard parameters)
    tx, ty, tz = 446.448, -125.157, 542.060
    s = -20.4894e-6
    arcsec_to_rad = math.pi / (180.0 * 3600.0)
    rx = 0.1502 * arcsec_to_rad
    ry = 0.2470 * arcsec_to_rad
    rz = 0.8421 * arcsec_to_rad

    x_2 = tx + (1.0 + s) * x_1 - rz * y_1 + ry * z_1
    y_2 = ty + rz * x_1 + (1.0 + s) * y_1 - rx * z_1
    z_2 = tz - ry * x_1 + rx * y_1 + (1.0 + s) * z_1

    # GRS80 / WGS84 ellipsoid
    a_2, b_2 = 6378137.000, 6356752.314245
    e2_2 = 1.0 - (b_2 * b_2) / (a_2 * a_2)
    p = math.hypot(x_2, y_2)
    lat = math.atan2(z_2, p * (1.0 - e2_2))
    for _ in range(8):
        nu_2 = a_2 / math.sqrt(1.0 - e2_2 * math.sin(lat) * math.sin(lat))
        new_lat = math.atan2(z_2 + e2_2 * nu_2 * math.sin(lat), p)
        if abs(new_lat - lat) < 1e-12:
            lat = new_lat
            break
        lat = new_lat
    lon = math.atan2(y_2, x_2)
    return math.degrees(lat), math.degrees(lon)


def osgb36_to_wgs84(easting: float, northing: float) -> tuple[float, float]:
    """Convert OSGB36 British National Grid (E, N) metres to WGS84 (lat, lon) degrees."""
    a, b = 6377563.396, 6356256.909
    f0 = 0.9996012717
    lat0 = math.radians(49.0)
    lon0 = math.radians(-2.0)
    n0 = -100000.0
    e0 = 400000.0
    e2 = 1.0 - (b * b) / (a * a)
    n = (a - b) / (a + b)
    n2 = n * n
    n3 = n2 * n

    lat = lat0
    m = 0.0
    for _ in range(30):
        lat = (northing - n0 - m) / (a * f0) + lat
        ma = (1.0 + n + 1.25 * n2 + 1.25 * n3) * (lat - lat0)
        mb = (3.0 * n + 3.0 * n2 + 2.625 * n3) * math.sin(lat - lat0) * math.cos(lat + lat0)
        mc = (1.875 * n2 + 1.875 * n3) * math.sin(2.0 * (lat - lat0)) * math.cos(2.0 * (lat + lat0))
        md = (35.0 / 24.0) * n3 * math.sin(3.0 * (lat - lat0)) * math.cos(3.0 * (lat + lat0))
        m = b * f0 * (ma - mb + mc - md)
        if abs(northing - n0 - m) < 1e-5:
            break

    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)
    tan_lat = math.tan(lat)
    nu = a * f0 / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
    rho = a * f0 * (1.0 - e2) / ((1.0 - e2 * sin_lat * sin_lat) ** 1.5)
    eta2 = nu / rho - 1.0

    sec_lat = 1.0 / cos_lat
    t2 = tan_lat * tan_lat
    t4 = t2 * t2
    t6 = t4 * t2

    vii = tan_lat / (2.0 * rho * nu)
    viii = tan_lat / (24.0 * rho * nu**3) * (5.0 + 3.0 * t2 + eta2 - 9.0 * t2 * eta2)
    ix = tan_lat / (720.0 * rho * nu**5) * (61.0 + 90.0 * t2 + 45.0 * t4)
    x = sec_lat / nu
    xi = sec_lat / (6.0 * nu**3) * (nu / rho + 2.0 * t2)
    xii = sec_lat / (120.0 * nu**5) * (5.0 + 28.0 * t2 + 24.0 * t4)
    xiia = sec_lat / (5040.0 * nu**7) * (61.0 + 662.0 * t2 + 1320.0 * t4 + 720.0 * t6)

    de = easting - e0
    de2 = de * de
    de3 = de2 * de
    de4 = de3 * de
    de5 = de4 * de
    de6 = de5 * de
    de7 = de6 * de

    lat_osgb = lat - vii * de2 + viii * de4 - ix * de6
    lon_osgb = lon0 + x * de - xi * de3 + xii * de5 - xiia * de7
    return _helmert_osgb36_to_wgs84(lat_osgb, lon_osgb)


# ---------------------------------------------------------------------------
# WKT parsing (handles optional SRID=27700; / SRID=4326; and optional Z/M)
# ---------------------------------------------------------------------------

_SRID_RE = re.compile(r"^\s*SRID\s*=\s*(\d+)\s*;\s*", re.I)
_WKT_TYPE_RE = re.compile(r"^\s*(MULTI(?:POINT|LINESTRING|POLYGON)|POINT|LINESTRING|POLYGON)\s*(?:Z|M|ZM)?\s*\((.*)\)\s*$", re.I | re.S)


def _split_top_level(text: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    tail = text[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_parens(text: str) -> str:
    s = text.strip()
    if s.startswith("(") and s.endswith(")"):
        return s[1:-1].strip()
    return s


def _convert_coord(token: str, srid: int) -> list[float] | None:
    nums = token.strip().split()
    if len(nums) < 2:
        return None
    try:
        x = float(nums[0])
        y = float(nums[1])
    except ValueError:
        return None

    if srid == 4326:
        lon, lat = x, y
    elif srid == 27700 or abs(x) > 180 or abs(y) > 90:
        lat, lon = osgb36_to_wgs84(x, y)
    else:
        lon, lat = x, y

    if not (49.0 <= lat <= 61.5 and -9.5 <= lon <= 2.5):
        return None
    return [round(lon, 5), round(lat, 5)]


def _parse_coord_seq(seq: str, srid: int) -> list[list[float]]:
    out: list[list[float]] = []
    for part in _split_top_level(seq):
        c = _convert_coord(_strip_parens(part), srid)
        if c is not None:
            out.append(c)
    return out


def parse_wkt_to_geojson(wkt: str) -> dict[str, Any] | None:
    if not wkt or not isinstance(wkt, str):
        return None
    srid = 27700  # D-TRO default CRS per DfT spatial referencing spec
    s = wkt.strip()
    m_srid = _SRID_RE.match(s)
    if m_srid:
        srid = int(m_srid.group(1))
        s = s[m_srid.end() :]
    m_type = _WKT_TYPE_RE.match(s)
    if not m_type:
        return None
    gtype = m_type.group(1).upper()
    body = m_type.group(2).strip()

    if gtype == "POINT":
        c = _convert_coord(body, srid)
        return {"type": "Point", "coordinates": c} if c else None
    if gtype == "MULTIPOINT":
        pts = _parse_coord_seq(body, srid)
        if not pts:
            return None
        return {"type": "Point", "coordinates": pts[0]} if len(pts) == 1 else {"type": "MultiPoint", "coordinates": pts}
    if gtype == "LINESTRING":
        coords = _parse_coord_seq(body, srid)
        return {"type": "LineString", "coordinates": coords} if len(coords) >= 2 else None
    if gtype == "MULTILINESTRING":
        lines = []
        for seg in _split_top_level(body):
            coords = _parse_coord_seq(_strip_parens(seg), srid)
            if len(coords) >= 2:
                lines.append(coords)
        if not lines:
            return None
        return {"type": "LineString", "coordinates": lines[0]} if len(lines) == 1 else {"type": "MultiLineString", "coordinates": lines}
    if gtype == "POLYGON":
        rings = []
        for ring_str in _split_top_level(body):
            coords = _parse_coord_seq(_strip_parens(ring_str), srid)
            if len(coords) >= 4:
                if coords[0] != coords[-1]:
                    coords.append(coords[0])
                rings.append(coords)
        return {"type": "Polygon", "coordinates": rings} if rings else None
    if gtype == "MULTIPOLYGON":
        polys = []
        for poly_str in _split_top_level(body):
            rings = []
            for ring_str in _split_top_level(_strip_parens(poly_str)):
                coords = _parse_coord_seq(_strip_parens(ring_str), srid)
                if len(coords) >= 4:
                    if coords[0] != coords[-1]:
                        coords.append(coords[0])
                    rings.append(coords)
            if rings:
                polys.append(rings)
        if not polys:
            return None
        return {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}
    return None


def _geometry_centroid(geom: dict[str, Any]) -> tuple[float, float] | None:
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return None
    if gtype == "Point":
        return float(coords[1]), float(coords[0])
    pts: list[list[float]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list) and len(node) >= 2 and isinstance(node[0], (int, float)):
            pts.append(node)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(coords)
    if not pts:
        return None
    if gtype == "LineString":
        mid = pts[len(pts) // 2]
        return float(mid[1]), float(mid[0])
    avg_lon = sum(p[0] for p in pts) / len(pts)
    avg_lat = sum(p[1] for p in pts) / len(pts)
    return avg_lat, avg_lon


def _geometry_bbox(geom: dict[str, Any]) -> tuple[float, float, float, float] | None:
    pts: list[list[float]] = []

    def walk(node: Any) -> None:
        if isinstance(node, list) and len(node) >= 2 and isinstance(node[0], (int, float)):
            pts.append(node)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(geom.get("coordinates"))
    if not pts:
        return None
    lats = [p[1] for p in pts]
    lons = [p[0] for p in pts]
    return min(lats), min(lons), max(lats), max(lons)


# ---------------------------------------------------------------------------
# D-TRO Condition / Time / Duration / Tariff helpers
# ---------------------------------------------------------------------------

def _collapse_days(days: list[str]) -> str:
    idx_set = {DAY_ORDER.index(d.lower()) for d in days if d.lower() in DAY_ORDER}
    if not idx_set:
        return "Daily"
    if len(idx_set) == 7:
        return "Daily"
    ordered = sorted(idx_set)
    ranges: list[tuple[int, int]] = []
    start = prev = ordered[0]
    for i in ordered[1:]:
        if i == prev + 1:
            prev = i
        else:
            ranges.append((start, prev))
            start = prev = i
    ranges.append((start, prev))
    labels: list[str] = []
    for a, b in ranges:
        da = DAY_SHORT[DAY_ORDER[a]]
        db = DAY_SHORT[DAY_ORDER[b]]
        if a == b:
            labels.append(da)
        elif b == a + 1:
            labels.append(f"{da}, {db}")
        else:
            labels.append(f"{da}-{db}")
    return ", ".join(labels)


def _fmt_hhmm(raw: str) -> str | None:
    m = re.match(r"^(\d{1,2}):(\d{2})", str(raw).strip())
    if not m:
        return None
    return f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"


def _parse_iso_duration_mins(raw: str | None) -> int | None:
    if not raw or not isinstance(raw, str):
        return None
    m = re.match(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", raw.strip().upper())
    if not m:
        return None
    days = int(m.group(1) or 0)
    hours = int(m.group(2) or 0)
    mins = int(m.group(3) or 0)
    secs = int(m.group(4) or 0)
    total = days * 1440 + hours * 60 + mins + (1 if secs >= 30 else 0)
    return total if total > 0 else None


def _fmt_duration_human(mins: int) -> str:
    if mins % 60 == 0:
        h = mins // 60
        return f"{h} hour" if h == 1 else f"{h} hours"
    if mins < 60:
        return f"{mins} mins"
    h, m = divmod(mins, 60)
    return f"{h}h {m}m"


def _fmt_rate_duration(raw: str | None) -> str:
    if not raw:
        return ""
    m = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$", raw.strip())
    if not m:
        return str(raw).strip()
    h = int(m.group(1))
    mins = int(m.group(2))
    secs = int(m.group(3) or 0)
    if secs == 59:
        mins += 1
        if mins == 60:
            h += 1
            mins = 0
    if h > 0 and mins == 0:
        return f"{h}h"
    if h > 0:
        return f"{h}h{mins}m"
    return f"{mins}m"


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    s = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            d = date.fromisoformat(s[:10])
            dt = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _walk_conditions(
    node: Any,
    parent_negated: bool = False,
) -> Iterator[tuple[dict[str, Any], bool]]:
    if not node:
        return
    if isinstance(node, list):
        for item in node:
            yield from _walk_conditions(item, parent_negated)
        return
    if not isinstance(node, dict):
        return
    if "conditionSet" in node:
        cs_val = node["conditionSet"]
        if isinstance(cs_val, list):
            for cs in cs_val:
                yield from _walk_conditions(cs, parent_negated)
            return
        if isinstance(cs_val, dict):
            cs_neg = parent_negated ^ bool(cs_val.get("negate", False))
            for child in cs_val.get("conditions") or []:
                yield from _walk_conditions(child, cs_neg)
            return
    if "conditions" in node and isinstance(node["conditions"], list):
        cs_neg = parent_negated ^ bool(node.get("negate", False))
        for child in node["conditions"]:
            yield from _walk_conditions(child, cs_neg)
        return
    eff_neg = parent_negated ^ bool(node.get("negate", False))
    yield node, eff_neg


def _extract_conditions_info(regulation: dict[str, Any]) -> dict[str, Any]:
    tv_entries: list[dict[str, Any]] = []
    time_clauses: list[str] = []
    max_stay_parts: list[str] = []
    tariff_parts: list[str] = []
    ev_exempt = False
    permit_types: list[str] = []
    earliest_start: datetime | None = None
    latest_end: datetime | None = None
    has_unbounded_tv = False

    roots: list[Any] = []
    if regulation.get("condition"):
        roots.append(regulation["condition"])
    if regulation.get("conditions"):
        roots.append(regulation["conditions"])
    if regulation.get("conditionSet"):
        roots.append({"conditionSet": regulation["conditionSet"]})

    for root in roots:
        for cond, negated in _walk_conditions(root):
            tv = cond.get("timeValidity")
            if isinstance(tv, dict) and not negated:
                tv_entries.append(tv)
                st = _parse_iso_dt(tv.get("start"))
                en = _parse_iso_dt(tv.get("end"))
                if st and (earliest_start is None or st < earliest_start):
                    earliest_start = st
                if en is None:
                    has_unbounded_tv = True
                elif latest_end is None or en > latest_end:
                    latest_end = en

                valid_periods = tv.get("validPeriod") or []
                for vp in valid_periods:
                    if not isinstance(vp, dict):
                        continue
                    days_list: list[str] = []
                    for rd in vp.get("recurringDayWeekMonthPeriod") or []:
                        if isinstance(rd, dict):
                            days_list.extend(rd.get("applicableDay") or [])
                    day_label = _collapse_days(days_list)
                    t_ranges: list[str] = []
                    for rt in vp.get("recurringTimePeriodOfDay") or []:
                        if isinstance(rt, dict):
                            s_hh = _fmt_hhmm(rt.get("startTimeOfPeriod", ""))
                            e_hh = _fmt_hhmm(rt.get("endTimeOfPeriod", ""))
                            if s_hh and e_hh:
                                if s_hh == "00:00" and e_hh in ("00:00", "23:59"):
                                    e_hh = "24:00"
                                t_ranges.append(f"{s_hh}-{e_hh}")
                    if t_ranges:
                        if day_label == "Daily" and t_ranges == ["00:00-24:00"]:
                            clause = "At Any Time"
                        else:
                            clause = f"{day_label} {', '.join(t_ranges)}"
                        if clause not in time_clauses:
                            time_clauses.append(clause)
                    elif days_list:
                        clause = f"{day_label} 00:00-24:00"
                        if clause not in time_clauses:
                            time_clauses.append(clause)

                    msnr = vp.get("maxStayNoReturn")
                    if isinstance(msnr, dict):
                        ms_txt = _fmt_max_stay(msnr)
                        if ms_txt and ms_txt not in max_stay_parts:
                            max_stay_parts.append(ms_txt)

            # Some schemas put maxStayNoReturn directly on the condition node
            if isinstance(cond.get("maxStayNoReturn"), dict) and not negated:
                ms_txt = _fmt_max_stay(cond["maxStayNoReturn"])
                if ms_txt and ms_txt not in max_stay_parts:
                    max_stay_parts.append(ms_txt)

            if isinstance(cond.get("rateTable"), dict) and not negated:
                t_txt = _fmt_rate_table(cond["rateTable"])
                if t_txt and t_txt not in tariff_parts:
                    tariff_parts.append(t_txt)

            vc = cond.get("vehicleCharacteristics")
            if isinstance(vc, dict) and negated:
                ft = vc.get("fuelType")
                ft_vals = ft if isinstance(ft, list) else ([ft] if isinstance(ft, str) else [])
                if any(str(v).lower() == "electric" for v in ft_vals):
                    ev_exempt = True

            pc = cond.get("permitCondition")
            if isinstance(pc, dict) and not negated:
                ptype = pc.get("type")
                if ptype == "other" and isinstance(pc.get("permitTypeExtension"), dict):
                    ptype = pc["permitTypeExtension"].get("value")
                if ptype and str(ptype) not in permit_types:
                    permit_types.append(str(ptype))

    return {
        "timesOfOperation": ", ".join(time_clauses) if time_clauses else "",
        "maximumStay": "; ".join(max_stay_parts) if max_stay_parts else "",
        "tariff": "; ".join(tariff_parts) if tariff_parts else "",
        "evExempt": ev_exempt,
        "permitTypes": permit_types,
        "earliestStart": earliest_start,
        "latestEnd": None if has_unbounded_tv else latest_end,
    }


def _fmt_max_stay(msnr: dict[str, Any]) -> str:
    ms_mins = _parse_iso_duration_mins(msnr.get("maxStay") or msnr.get("maximumStay"))
    nr_mins = _parse_iso_duration_mins(msnr.get("noReturn") or msnr.get("noReturnPeriod"))
    parts: list[str] = []
    if ms_mins is not None:
        parts.append(_fmt_duration_human(ms_mins))
    if nr_mins is not None:
        parts.append(f"no return {_fmt_duration_human(nr_mins)}")
    if not parts:
        return ""
    if len(parts) == 2:
        return f"{parts[0]} ({parts[1]})"
    return parts[0]


def _extract_max_stay_from_desc(desc: str) -> str:
    if not desc:
        return ""
    m = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?)\b(?:\s*,?\s*no\s+return(?:\s+within)?\s+(\d+(?:\.\d+)?)\s*(hours?|hrs?|minutes?|mins?))?",
        desc,
        re.I,
    )
    if not m:
        return ""
    val = m.group(1)
    unit = "hour" if m.group(2).lower().startswith("h") else "min"
    unit_p = f"{unit}s" if val != "1" else unit
    out = f"{val} {unit_p}"
    if m.group(3) and m.group(4):
        nr_val = m.group(3)
        nr_unit = "hour" if m.group(4).lower().startswith("h") else "min"
        nr_unit_p = f"{nr_unit}s" if nr_val != "1" else nr_unit
        out = f"{out} (no return {nr_val} {nr_unit_p})"
    return out


def _fmt_rate_table(rate_table: dict[str, Any]) -> str:
    collections = rate_table.get("rateLineCollection") or []
    snippets: list[str] = []
    for col in collections:
        if not isinstance(col, dict):
            continue
        currency = "£" if str(col.get("applicableCurrency", "GBP")).upper() == "GBP" else f"{col.get('applicableCurrency')} "
        lines = col.get("rateLine") or []
        tier_txts: list[str] = []
        for rl in lines[:3]:
            if not isinstance(rl, dict):
                continue
            val = rl.get("value")
            if val is None:
                continue
            dur = _fmt_rate_duration(rl.get("durationEnd"))
            price = f"{currency}{float(val):.2f}"
            tier_txts.append(f"{price} ({dur})" if dur else price)
        max_val = col.get("maxValueCollection")
        if max_val is not None:
            tier_txts.append(f"max {currency}{float(max_val):.2f}")
        if tier_txts:
            snippets.append(", ".join(tier_txts))
    return "; ".join(snippets[:2])


def _extract_geometries(place: dict[str, Any]) -> list[dict[str, Any]]:
    geoms: list[dict[str, Any]] = []
    containers = [place]
    if isinstance(place.get("geometry"), dict):
        containers.append(place["geometry"])

    candidates = [
        ("linearGeometry", "linestring"),
        ("linearGeometry", "lineString"),
        ("directedLinear", "directedLineString"),
        ("polygon", "polygon"),
        ("pointGeometry", "point"),
    ]
    for container in containers:
        for obj_key, field_key in candidates:
            sub = container.get(obj_key)
            if isinstance(sub, dict) and sub.get(field_key):
                g = parse_wkt_to_geojson(sub[field_key])
                if g:
                    geoms.append(g)
            elif isinstance(sub, list):
                for item in sub:
                    if isinstance(item, dict) and item.get(field_key):
                        g = parse_wkt_to_geojson(item[field_key])
                        if g:
                            geoms.append(g)
    return geoms


def _extract_street_name(place_desc: str, tro_name: str, fallback: str) -> str:
    if place_desc:
        cleaned = re.sub(r"\s*\{[^}]*\}\s*", "", place_desc).strip()
        first = cleaned.split(",")[0].strip()
        if 2 <= len(first) <= 80:
            return first
    if tro_name:
        m = re.search(r"\(([^()]{3,60})\)", tro_name)
        if m:
            first = m.group(1).split(",")[0].strip()
            if 2 <= len(first) <= 80:
                return first
        return tro_name[:80].strip()
    return fallback


# ---------------------------------------------------------------------------
# Record parser (supports v3.5.x, v4.0.0, v5.0.0)
# ---------------------------------------------------------------------------

def parse_dtro_record(
    record: dict[str, Any],
    as_of: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Parse one D-TRO envelope/object into (spots, cpz_zones).
    Accepts either {"schemaVersion": ..., "data": {"source": ...}} or raw {"source": ...}.
    """
    spots: list[dict[str, Any]] = []
    cpz_zones: list[dict[str, Any]] = []

    data = record.get("data") if isinstance(record.get("data"), dict) else record
    source = data.get("source") if isinstance(data.get("source"), dict) else None
    if not source:
        return spots, cpz_zones

    src_action = str(source.get("actionType") or "").lower()
    if src_action == "fullrevoke":
        return spots, cpz_zones

    tro_name = str(source.get("troName") or "").strip()
    as_of_start = datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc)
    suspension_horizon = as_of_start + timedelta(days=7)

    provisions = source.get("provision") or []
    for p_idx, prov in enumerate(provisions):
        if not isinstance(prov, dict):
            continue
        prov_action = str(prov.get("actionType") or "").lower()
        if prov_action == "revoke":
            continue

        reporting = str(prov.get("orderReportingPoint") or "").lower()
        if "proposal" in reporting or "consultation" in reporting:
            continue

        reg_raw = prov.get("regulation")
        regs = reg_raw if isinstance(reg_raw, list) else ([reg_raw] if isinstance(reg_raw, dict) else [])
        if not regs:
            continue

        prov_ref = str(prov.get("reference") or f"{source.get('reference', 'unknown')}-{p_idx}")
        prov_desc = str(prov.get("provisionDescription") or "").strip()
        places = prov.get("regulatedPlace") or []

        for r_idx, reg in enumerate(regs):
            if not isinstance(reg, dict):
                continue

            # v5 uses regulation.regulationType; v3.x/v4 uses regulation.generalRegulation.regulationType
            reg_type = reg.get("regulationType")
            if not reg_type and isinstance(reg.get("generalRegulation"), dict):
                reg_type = reg["generalRegulation"].get("regulationType")
            if not reg_type or not isinstance(reg_type, str):
                continue

            if reg_type not in REGULATION_LABELS and reg_type not in CPZ_TYPES:
                continue

            cond_info = _extract_conditions_info(reg)

            # Skip expired orders / TTROs
            latest_end: datetime | None = cond_info["latestEnd"]
            if latest_end is not None and latest_end < as_of_start:
                continue

            earliest_start: datetime | None = cond_info["earliestStart"]
            if reg_type in SUSPENSION_TYPES and earliest_start is not None and earliest_start > suspension_horizon:
                continue

            times_str = cond_info["timesOfOperation"]
            if reg_type in NO_WAITING_TYPES and re.search(
                r"\bno\s+(?:waiting|stopping)\s+(?:at\s+any\s+time|at\s+all\s+times|24\s*h)|\bdouble\s+(?:yellow|red)\s+lines?\b",
                prov_desc,
                re.I,
            ):
                times_str = "At Any Time"
            elif times_str == "Daily 00:00-24:00":
                times_str = "At Any Time"
            elif not times_str and (reg_type in NO_WAITING_TYPES or reg_type in REGULATION_LABELS):
                times_str = "At Any Time"

            max_stay = cond_info["maximumStay"]
            if not max_stay and reg_type == "kerbsideLimitedWaiting":
                max_stay = _extract_max_stay_from_desc(prov_desc)

            for pl_idx, place in enumerate(places):
                if not isinstance(place, dict):
                    continue
                pl_type = str(place.get("type") or "regulationLocation")
                if pl_type == "diversionRoute":
                    continue

                geoms = _extract_geometries(place)
                if not geoms:
                    continue

                place_desc = str(place.get("description") or "").strip()
                street_name = _extract_street_name(place_desc, tro_name, "Restricted Street")

                if reg_type in CPZ_TYPES:
                    for g_idx, g in enumerate(geoms):
                        if g["type"] not in ("Polygon", "MultiPolygon"):
                            continue
                        digest = hashlib.sha1(f"{prov_ref}:{r_idx}:{pl_idx}:{g_idx}:{reg_type}".encode()).hexdigest()[:12]
                        cpz_zones.append({
                            "id": f"dtro-cpz-{digest}",
                            "code": "RPZ" if "Restricted" in reg_type else "CPZ",
                            "name": street_name,
                            "weekdayHours": times_str or "See sign",
                            "saturdayHours": times_str or "See sign",
                            "timesOfOperation": times_str or "At Any Time",
                            "geometry": g,
                        })
                    continue

                category, restriction_raw, human_label = REGULATION_LABELS[reg_type]
                if reg_type in ("kerbsideNoStopping", "kerbsideNoWaiting") and cond_info["evExempt"]:
                    category = "ev"
                    restriction_raw = "EV Charging Only"
                    human_label = "EV Charging Only"

                sub_parts = [human_label]
                if prov_desc and prov_desc.lower() != human_label.lower():
                    sub_parts.append(prov_desc[:90])
                subtitle = " · ".join(sub_parts)

                for g_idx, g in enumerate(geoms):
                    centroid = _geometry_centroid(g)
                    if not centroid:
                        continue
                    lat, lon = centroid
                    digest = hashlib.sha1(f"{prov_ref}:{r_idx}:{pl_idx}:{g_idx}:{reg_type}".encode()).hexdigest()[:12]
                    spot: dict[str, Any] = {
                        "id": f"dtro-{digest}",
                        "source": "dft-dtro",
                        "category": category,
                        "name": street_name,
                        "subtitle": subtitle,
                        "lat": round(lat, 5),
                        "lon": round(lon, 5),
                        "restrictionRaw": restriction_raw,
                        "timesOfOperation": times_str,
                        "lastUpdated": as_of.isoformat(),
                    }
                    if g["type"] in ("LineString", "MultiLineString"):
                        spot["lineGeometry"] = g
                    if max_stay:
                        spot["maximumStay"] = max_stay
                    if cond_info["tariff"]:
                        spot["tariff"] = cond_info["tariff"]
                    if reg_type in SUSPENSION_TYPES:
                        spot["suspended"] = True
                        spot["suspensionNote"] = prov_desc or tro_name or "Active DfT D-TRO parking suspension."
                    spots.append(spot)

    return spots, cpz_zones


# ---------------------------------------------------------------------------
# Recursive spatial tiling
# ---------------------------------------------------------------------------

def _spots_bbox(spots: list[dict[str, Any]], zones: list[dict[str, Any]]) -> list[float]:
    min_lat, min_lon, max_lat, max_lon = 90.0, 180.0, -90.0, -180.0
    for s in spots:
        lat, lon = float(s["lat"]), float(s["lon"])
        if lat < min_lat:
            min_lat = lat
        if lat > max_lat:
            max_lat = lat
        if lon < min_lon:
            min_lon = lon
        if lon > max_lon:
            max_lon = lon
    for z in zones:
        bb = _geometry_bbox(z["geometry"])
        if bb:
            min_lat = min(min_lat, bb[0])
            min_lon = min(min_lon, bb[1])
            max_lat = max(max_lat, bb[2])
            max_lon = max(max_lon, bb[3])
    return [round(min_lat, 5), round(min_lon, 5), round(max_lat, 5), round(max_lon, 5)]


def _split_tiles(spots: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    if len(spots) <= MAX_TILE_SPOTS:
        est = len(json.dumps(spots, separators=(",", ":")))
        if est <= MAX_TILE_BYTES or len(spots) <= 10:
            return [spots]
    lats = [s["lat"] for s in spots]
    lons = [s["lon"] for s in spots]
    lat_span = max(lats) - min(lats)
    lon_span = max(lons) - min(lons)
    if lat_span == 0 and lon_span == 0:
        mid = len(spots) // 2
        return _split_tiles(spots[:mid]) + _split_tiles(spots[mid:])
    key = (lambda s: s["lat"]) if lat_span >= lon_span else (lambda s: s["lon"])
    ordered = sorted(spots, key=key)
    mid = len(ordered) // 2
    return _split_tiles(ordered[:mid]) + _split_tiles(ordered[mid:])


def write_dtro_tiles(
    spots: list[dict[str, Any]],
    cpz_zones: list[dict[str, Any]],
    output_dir: str | Path,
    as_of: date,
) -> dict[str, Any]:
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    for old in out_path.glob("dtro-*.json"):
        old.unlink()

    # Deduplicate by deterministic id (latest record wins)
    dedup_spots = list({s["id"]: s for s in spots}.values())
    dedup_zones = list({z["id"]: z for z in cpz_zones}.values())

    areas: list[dict[str, Any]] = []
    if dedup_spots:
        tiles = _split_tiles(dedup_spots)
        zone_buckets: list[list[dict[str, Any]]] = [[] for _ in tiles]
        tile_bboxes = [_spots_bbox(t, []) for t in tiles]

        for z in dedup_zones:
            c = _geometry_centroid(z["geometry"])
            if not c:
                continue
            zlat, zlon = c
            best_idx = 0
            best_dist = float("inf")
            for idx, bb in enumerate(tile_bboxes):
                clat = (bb[0] + bb[2]) / 2
                clon = (bb[1] + bb[3]) / 2
                d = (zlat - clat) ** 2 + (zlon - clon) ** 2
                if d < best_dist:
                    best_dist = d
                    best_idx = idx
            zone_buckets[best_idx].append(z)

        for idx, (t_spots, t_zones) in enumerate(zip(tiles, zone_buckets), start=1):
            tid = f"dtro-{idx}"
            bbox = _spots_bbox(t_spots, t_zones)
            payload = {
                "id": tid,
                "name": "DfT D-TRO",
                "spots": t_spots,
                "cpzZones": t_zones,
            }
            (out_path / f"{tid}.json").write_text(
                json.dumps(payload, separators=(",", ":")),
                encoding="utf-8",
            )
            areas.append({
                "id": tid,
                "name": "DfT D-TRO",
                "file": f"./data/dtro/{tid}.json",
                "bbox": bbox,
                "streetCount": len(t_spots),
                "cpzCount": len(t_zones),
                "coverage": "hd-bays",
            })
    elif dedup_zones:
        tid = "dtro-1"
        bbox = _spots_bbox([], dedup_zones)
        payload = {"id": tid, "name": "DfT D-TRO", "spots": [], "cpzZones": dedup_zones}
        (out_path / f"{tid}.json").write_text(
            json.dumps(payload, separators=(",", ":")),
            encoding="utf-8",
        )
        areas.append({
            "id": tid,
            "name": "DfT D-TRO",
            "file": f"./data/dtro/{tid}.json",
            "bbox": bbox,
            "streetCount": 0,
            "cpzCount": len(dedup_zones),
            "coverage": "hd-bays",
        })

    manifest = {
        "generatedAt": as_of.isoformat(),
        "source": "dft-dtro",
        "totalSpots": len(dedup_spots),
        "totalCpzZones": len(dedup_zones),
        "areas": areas,
    }
    (out_path / "index.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


# ---------------------------------------------------------------------------
# Record streaming (offline files & bulk DfT signed-URL downloads)
# ---------------------------------------------------------------------------

def _iter_records_from_obj(obj: Any) -> Iterator[dict[str, Any]]:
    if isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                yield item
    elif isinstance(obj, dict):
        if "source" in obj or ("data" in obj and isinstance(obj.get("data"), dict) and "source" in obj["data"]):
            yield obj
            return
        for key in ("data", "records", "items", "results", "dtros"):
            if key in obj and isinstance(obj[key], list):
                for item in obj[key]:
                    if isinstance(item, dict):
                        yield item
                return


def _iter_records_from_csv_stream(text_stream: io.TextIOBase) -> Iterator[dict[str, Any]]:
    reader = csv.DictReader(text_stream)
    if not reader.fieldnames:
        return
    data_col = None
    sv_col = None
    for name in reader.fieldnames:
        cleaned = name.lstrip("\ufeff").strip().lower()
        if cleaned == "data":
            data_col = name
        elif cleaned == "schemaversion":
            sv_col = name
    if not data_col:
        return
    for row in reader:
        raw_json = row.get(data_col)
        if not raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            if "source" in parsed:
                yield {"schemaVersion": row.get(sv_col, "") if sv_col else "", "data": parsed}
            else:
                yield from _iter_records_from_obj(parsed)


def _iter_records_from_bytes(raw: bytes, filename: str) -> Iterator[dict[str, Any]]:
    low = filename.lower()
    if low.endswith(".gz"):
        raw = gzip.decompress(raw)
        low = low[:-3]
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return
    if low.endswith(".csv"):
        yield from _iter_records_from_csv_stream(io.StringIO(text))
        return
    if low.endswith(".ndjson") or low.endswith(".jsonl"):
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield from _iter_records_from_obj(json.loads(line))
            except json.JSONDecodeError:
                continue
        return
    try:
        yield from _iter_records_from_obj(json.loads(text))
    except json.JSONDecodeError:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield from _iter_records_from_obj(json.loads(line))
            except json.JSONDecodeError:
                continue


def iter_records_from_path(path: Path) -> Iterator[dict[str, Any]]:
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if child.is_file() and child.suffix.lower() in (".csv", ".json", ".ndjson", ".jsonl", ".gz", ".zip"):
                yield from iter_records_from_path(child)
        return
    low = path.name.lower()
    if low.endswith(".csv"):
        with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            yield from _iter_records_from_csv_stream(fh)
        return
    if low.endswith(".csv.gz"):
        with gzip.open(path, "rt", encoding="utf-8-sig", errors="replace", newline="") as fh:
            yield from _iter_records_from_csv_stream(fh)
        return
    if low.endswith(".zip") or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            for name in sorted(zf.namelist()):
                if name.endswith("/"):
                    continue
                if name.lower().endswith((".csv", ".json", ".ndjson", ".jsonl", ".gz")):
                    yield from _iter_records_from_bytes(zf.read(name), name)
        return
    yield from _iter_records_from_bytes(path.read_bytes(), path.name)


# ---------------------------------------------------------------------------
# DfT D-TRO Production API client (OpenAPI v1.7.1)
# ---------------------------------------------------------------------------

def get_access_token(base_url: str, api_key: str, api_secret: str) -> str:
    url = f"{base_url.rstrip('/')}/oauth-generator"
    creds = base64.b64encode(f"{api_key}:{api_secret}".encode("utf-8")).decode("ascii")
    body = urllib.parse.urlencode({"grant_type": "client_credentials"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Basic {creds}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    token = data.get("access_token")
    if not token:
        raise RuntimeError("DfT D-TRO oauth-generator response did not include access_token.")
    return str(token)


def _api_headers(token: str, app_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "x-app-id": app_id,
        "X-Correlation-ID": str(uuid.uuid4()),
        "Accept": "application/json, text/plain",
        "Content-Type": "application/json",
    }


def _fetch_all_mode(base_url: str, token: str, app_id: str) -> Iterator[dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/dtros/all",
        method="GET",
        headers=_api_headers(token, app_id),
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        raw_text = resp.read().decode("utf-8").strip()

    # OpenAPI permits JSON string OR plain text URI
    if raw_text.startswith('"') and raw_text.endswith('"'):
        signed_url = json.loads(raw_text)
    elif raw_text.startswith("{"):
        signed_obj = json.loads(raw_text)
        signed_url = signed_obj.get("url") or signed_obj.get("signedUrl") or ""
    else:
        signed_url = raw_text

    if not signed_url.startswith(("http://", "https://")):
        raise RuntimeError("Unexpected response from /dtros/all: did not receive a signed download URL.")

    parsed = urllib.parse.urlparse(signed_url)
    suffix = Path(parsed.path).suffix or ".json"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
        with urllib.request.urlopen(signed_url, timeout=300) as dl:
            while True:
                chunk = dl.read(1024 * 1024)
                if not chunk:
                    break
                tmp.write(chunk)
        tmp.flush()
        yield from iter_records_from_path(Path(tmp.name))


def _fetch_search_mode(base_url: str, token: str, app_id: str) -> Iterator[dict[str, Any]]:
    seen_ids: set[str] = set()
    url_search = f"{base_url.rstrip('/')}/search"

    for reg_type in PARKING_SEARCH_TYPES:
        page = 1
        while True:
            payload = json.dumps({
                "page": page,
                "pageSize": 50,
                "queries": [{"regulationType": reg_type}],
            }).encode("utf-8")
            req = urllib.request.Request(
                url_search,
                data=payload,
                method="POST",
                headers=_api_headers(token, app_id),
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    break
                raise

            results = body.get("results") or body.get("items") or body.get("data") or []
            if not results:
                break
            for item in results:
                dtro_id = item.get("id") or item.get("dtroId")
                if dtro_id:
                    seen_ids.add(str(dtro_id))
            total_pages = body.get("totalPages")
            if total_pages is not None and page >= int(total_pages):
                break
            if len(results) < 50:
                break
            page += 1

    print(f"Found {len(seen_ids)} unique parking D-TRO IDs via /search.")
    for dtro_id in sorted(seen_ids):
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/dtros/{urllib.parse.quote(dtro_id)}",
            method="GET",
            headers=_api_headers(token, app_id),
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            yield json.loads(resp.read().decode("utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync UK DfT D-TRO parking orders into tiled GeoJSON/JSON chunks.")
    parser.add_argument("--mode", choices=("all", "search"), default="all", help="DfT API fetch mode (default: all).")
    parser.add_argument("--input", help="Offline input path (.json, .ndjson, .zip, .gz, or directory).")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR, help=f"Output directory (default: {DEFAULT_OUTPUT_DIR}).")
    parser.add_argument("--as-of", default=datetime.now(timezone.utc).date().isoformat(), help="Active date YYYY-MM-DD.")
    args = parser.parse_args(argv)

    as_of = date.fromisoformat(args.as_of)

    if args.input:
        records = iter_records_from_path(Path(args.input))
    else:
        base_url = os.environ.get("DTRO_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        api_key = os.environ.get("DTRO_API_KEY", "").strip()
        api_secret = os.environ.get("DTRO_API_SECRET", "").strip()
        app_id = os.environ.get("DTRO_APP_ID", "").strip() or str(uuid.uuid4())
        if not api_key or not api_secret:
            print(
                "Missing DTRO_API_KEY / DTRO_API_SECRET environment variables. "
                "Register free at https://d-tro.dft.gov.uk or pass --input for offline mode.",
                file=sys.stderr,
            )
            return 2
        token = get_access_token(base_url, api_key, api_secret)
        if args.mode == "all":
            records = _fetch_all_mode(base_url, token, app_id)
        else:
            records = _fetch_search_mode(base_url, token, app_id)

    all_spots: list[dict[str, Any]] = []
    all_zones: list[dict[str, Any]] = []
    record_count = 0
    for rec in records:
        record_count += 1
        s_list, z_list = parse_dtro_record(rec, as_of)
        all_spots.extend(s_list)
        all_zones.extend(z_list)

    manifest = write_dtro_tiles(all_spots, all_zones, args.output_dir, as_of)
    print(
        f"Processed {record_count} D-TRO records -> "
        f"{manifest['totalSpots']} kerbside spots, {manifest['totalCpzZones']} CPZ polygons, "
        f"{len(manifest['areas'])} tile(s) in {args.output_dir}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
