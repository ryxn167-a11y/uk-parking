import type { GeoLineGeometry } from '../types';

export interface LatLon {
  lat: number;
  lon: number;
}

export interface WalkEstimate {
  straightMeters: number;
  walkMeters: number;
  walkMins: number;
  distanceLabel: string;
  summary: string;
}

export interface GoogleMapsLinks {
  lat: number;
  lon: number;
  coordText: string;
  openPinUrl: string;
  driveUrl: string;
  streetViewUrl: string;
  shareTitle: string;
  shareText: string;
}

const EARTH_RADIUS_M = 6_371_000;

export function haversineMeters(a: LatLon, b: LatLon): number {
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const dLat = toRad(b.lat - a.lat);
  const dLon = toRad(b.lon - a.lon);
  const lat1 = toRad(a.lat);
  const lat2 = toRad(b.lat);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
  return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

/**
 * Estimates urban walking time/distance from a parking point to the searched destination.
 * Uses a 1.25x street-grid detour factor at 80 m/min (~4.8 km/h).
 */
export function estimateWalk(from: LatLon, to: LatLon): WalkEstimate {
  const straightMeters = Math.round(haversineMeters(from, to));
  const rawWalk = Math.max(20, Math.round(straightMeters * 1.25));
  const walkMeters = rawWalk < 1000 ? Math.round(rawWalk / 10) * 10 : Math.round(rawWalk / 50) * 50;
  const walkMins = Math.max(1, Math.round(walkMeters / 80));
  const distanceLabel =
    walkMeters < 1000 ? `${walkMeters} m` : `${(walkMeters / 1000).toFixed(1)} km`;
  return {
    straightMeters,
    walkMeters,
    walkMins,
    distanceLabel,
    summary: `~${walkMins} min walk (${distanceLabel})`,
  };
}

function projectOntoSegment(
  pLon: number,
  pLat: number,
  aLon: number,
  aLat: number,
  bLon: number,
  bLat: number,
  cosLat: number
): { lon: number; lat: number; distSq: number } {
  const ax = aLon * cosLat;
  const ay = aLat;
  const bx = bLon * cosLat;
  const by = bLat;
  const px = pLon * cosLat;
  const py = pLat;

  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  let t = 0;
  if (lenSq > 0) {
    t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq));
  }
  const projLon = aLon + t * (bLon - aLon);
  const projLat = aLat + t * (bLat - aLat);
  const ex = (pLon - projLon) * cosLat;
  const ey = pLat - projLat;
  return { lon: projLon, lat: projLat, distSq: ex * ex + ey * ey };
}

/**
 * Snaps a map click along a street polyline to the closest point on that street so
 * Google Maps / Android Auto navigates to the exact end of the street the driver tapped.
 */
export function snapPointToGeometry(
  clicked: LatLon | null | undefined,
  geometry: GeoLineGeometry | undefined,
  fallback: LatLon
): LatLon {
  if (!clicked || !geometry) {
    return {
      lat: Number(fallback.lat.toFixed(6)),
      lon: Number(fallback.lon.toFixed(6)),
    };
  }

  const lines: number[][][] =
    geometry.type === 'LineString'
      ? [geometry.coordinates as number[][]]
      : (geometry.coordinates as number[][][]);

  const cosLat = Math.cos((clicked.lat * Math.PI) / 180);
  let best: { lon: number; lat: number; distSq: number } | null = null;

  for (const line of lines) {
    for (let i = 0; i < line.length - 1; i++) {
      const a = line[i];
      const b = line[i + 1];
      if (!a || !b || a.length < 2 || b.length < 2) continue;
      const cand = projectOntoSegment(clicked.lon, clicked.lat, a[0], a[1], b[0], b[1], cosLat);
      if (!best || cand.distSq < best.distSq) {
        best = cand;
      }
    }
  }

  if (!best) {
    return {
      lat: Number(fallback.lat.toFixed(6)),
      lon: Number(fallback.lon.toFixed(6)),
    };
  }

  return {
    lat: Number(best.lat.toFixed(6)),
    lon: Number(best.lon.toFixed(6)),
  };
}

/**
 * Builds official cross-platform Google Maps Universal URLs optimised for Android Auto
 * & mobile browsers/PWAs:
 * - openPinUrl: drops a pin in the Google Maps app (automatically saved to Recents for Android Auto)
 * - driveUrl: launches turn-by-turn driving navigation directly (pushes straight to Android Auto)
 */
export function buildGoogleMapsLinks(opts: {
  lat: number;
  lon: number;
  name: string;
  subtitle?: string;
  statusBadge?: string;
  destinationLabel?: string;
  walkSummary?: string;
}): GoogleMapsLinks {
  const lat = Number(opts.lat.toFixed(6));
  const lon = Number(opts.lon.toFixed(6));
  const coordText = `${lat.toFixed(5)}, ${lon.toFixed(5)}`;
  const query = encodeURIComponent(`${lat},${lon}`);

  const openPinUrl = `https://www.google.com/maps/search/?api=1&query=${query}`;
  const driveUrl = `https://www.google.com/maps/dir/?api=1&destination=${query}&travelmode=driving&dir_action=navigate`;
  const streetViewUrl = `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${lat},${lon}`;

  const shareTitle = opts.statusBadge ? `${opts.name} (${opts.statusBadge})` : opts.name;
  const textParts = [
    opts.subtitle ? `${opts.name} — ${opts.subtitle}` : opts.name,
    opts.statusBadge ? `Parking: ${opts.statusBadge}` : '',
    opts.destinationLabel && opts.walkSummary
      ? `${opts.walkSummary} to ${opts.destinationLabel}`
      : '',
  ].filter(Boolean);

  return {
    lat,
    lon,
    coordText,
    openPinUrl,
    driveUrl,
    streetViewUrl,
    shareTitle,
    shareText: textParts.join(' · '),
  };
}
