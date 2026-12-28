import type { BBox, CpzZone, GeoLineGeometry, GeoPolygonGeometry, ParkingCategory, ParkingSpot } from '../types';

const CAMDEN_BOUNDS: BBox = {
  south: 51.512,
  west: -0.218,
  north: 51.576,
  east: -0.102,
};

interface CamdenBayRow {
  unique_identifier?: string;
  restriction_type?: string;
  parking_spaces?: string;
  times_of_operation?: string;
  maximum_stay?: string;
  tariff?: string;
  cashless_identifier?: string;
  road_name?: string;
  postcode?: string;
  controlled_parking_zone?: string;
  latitude?: string;
  longitude?: string;
  epsg_4326_geojson_geometry?: string;
  last_uploaded?: string;
}

interface CamdenCpzRow {
  identifier?: string;
  controlled_parking_zone_code?: string;
  controlled_parking_zone_name?: string;
  control_monday_to_friday?: string;
  control_saturday?: string;
  location?: string | GeoPolygonGeometry;
}

interface CamdenSuspensionRow {
  space_identifier?: string;
  suspension_status?: string;
  road_name?: string;
  controlled_parking_zone?: string;
  location_point?: { type?: string; coordinates?: [number, number] };
  last_uploaded?: string;
}

let cachedCpzs: CpzZone[] | null = null;
let cachedSuspendedBayIds: Set<string> | null = null;
let cachedSuspensionSpots: ParkingSpot[] | null = null;
const bayCache = new Map<string, ParkingSpot>();

export function intersectsCamden(bbox: BBox): boolean {
  return !(
    bbox.east < CAMDEN_BOUNDS.west ||
    bbox.west > CAMDEN_BOUNDS.east ||
    bbox.north < CAMDEN_BOUNDS.south ||
    bbox.south > CAMDEN_BOUNDS.north
  );
}

function titleCase(str: string): string {
  return str
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .replace(/\bEv\b/g, 'EV');
}

function mapCategory(raw: string): ParkingCategory {
  const r = raw.toLowerCase();
  if (r.includes('disabled') || r.includes('blue badge')) return 'disabled';
  if (r.includes('electric') || r.includes('ev ')) return 'ev';
  if (r.includes('motorcycle')) return 'motorcycle';
  if (r.includes('loading')) return 'loading';
  return 'on-street';
}

function safeParseLine(raw?: string): GeoLineGeometry | undefined {
  if (!raw) return undefined;
  try {
    const parsed = JSON.parse(raw) as GeoLineGeometry;
    if (parsed && (parsed.type === 'LineString' || parsed.type === 'MultiLineString')) {
      return parsed;
    }
  } catch {
    // Ignore malformed geometry
  }
  return undefined;
}

function safeParsePolygon(raw?: string | GeoPolygonGeometry): GeoPolygonGeometry | undefined {
  if (!raw) return undefined;
  if (typeof raw === 'object' && (raw.type === 'Polygon' || raw.type === 'MultiPolygon')) {
    return raw;
  }
  if (typeof raw === 'string') {
    try {
      const jsonReady = raw.replace(/'/g, '"');
      const parsed = JSON.parse(jsonReady) as GeoPolygonGeometry;
      if (parsed && (parsed.type === 'Polygon' || parsed.type === 'MultiPolygon')) {
        return parsed;
      }
    } catch {
      // Ignore malformed polygon
    }
  }
  return undefined;
}

export async function loadCamdenSuspensions(): Promise<{
  bayIds: Set<string>;
  spots: ParkingSpot[];
}> {
  if (cachedSuspendedBayIds && cachedSuspensionSpots) {
    return { bayIds: cachedSuspendedBayIds, spots: cachedSuspensionSpots };
  }

  const bayIds = new Set<string>();
  const spots: ParkingSpot[] = [];

  try {
    const params = new URLSearchParams({
      $where: "suspension_status = 'Suspended'",
      $select: 'space_identifier,suspension_status,road_name,controlled_parking_zone,location_point,last_uploaded',
      $limit: '500',
    });
    const res = await fetch(`https://opendata.camden.gov.uk/resource/av3b-8trg.json?${params}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const rows = (await res.json()) as CamdenSuspensionRow[];

    const seenBayKeys = new Set<string>();
    for (const row of rows) {
      const spaceId = row.space_identifier ?? '';
      // Space identifier is usually <bay_unique_id><3-digit-space-index>
      const bayPrefix = spaceId.length > 3 ? spaceId.slice(0, -3) : spaceId;
      if (bayPrefix) bayIds.add(bayPrefix);

      const coords = row.location_point?.coordinates;
      if (!coords || coords.length < 2) continue;
      const dedupeKey = bayPrefix || spaceId;
      if (seenBayKeys.has(dedupeKey)) continue;
      seenBayKeys.add(dedupeKey);

      spots.push({
        id: `camden-susp-${dedupeKey}`,
        source: 'camden',
        category: 'suspended',
        name: row.road_name ? titleCase(row.road_name) : 'Suspended Bay',
        subtitle: 'Active Parking Suspension',
        lat: coords[1],
        lon: coords[0],
        restrictionRaw: 'suspended',
        timesOfOperation: 'at any time',
        cpz: row.controlled_parking_zone,
        suspended: true,
        suspensionNote: 'Reported as Suspended in Camden live suspensions feed.',
        lastUpdated: row.last_uploaded,
      });
    }
  } catch {
    // Non-fatal: continue without suspension layer
  }

  cachedSuspendedBayIds = bayIds;
  cachedSuspensionSpots = spots;
  return { bayIds, spots };
}

export async function fetchCamdenBays(bbox: BBox, signal?: AbortSignal): Promise<ParkingSpot[]> {
  if (!intersectsCamden(bbox)) return [];

  const { bayIds: suspendedIds } = await loadCamdenSuspensions();

  // Clamp bbox to Camden bounds and query Socrata spatially
  const south = Math.max(bbox.south, CAMDEN_BOUNDS.south);
  const north = Math.min(bbox.north, CAMDEN_BOUNDS.north);
  const west = Math.max(bbox.west, CAMDEN_BOUNDS.west);
  const east = Math.min(bbox.east, CAMDEN_BOUNDS.east);

  const params = new URLSearchParams({
    $where: `within_box(location, ${north.toFixed(5)}, ${west.toFixed(5)}, ${south.toFixed(5)}, ${east.toFixed(5)})`,
    $select: [
      'unique_identifier',
      'restriction_type',
      'parking_spaces',
      'times_of_operation',
      'maximum_stay',
      'tariff',
      'cashless_identifier',
      'road_name',
      'postcode',
      'controlled_parking_zone',
      'latitude',
      'longitude',
      'epsg_4326_geojson_geometry',
      'last_uploaded',
    ].join(','),
    $limit: '650',
  });

  const res = await fetch(`https://opendata.camden.gov.uk/resource/7hiv-3r9k.json?${params}`, { signal });
  if (!res.ok) throw new Error(`Camden API HTTP ${res.status}`);
  const rows = (await res.json()) as CamdenBayRow[];

  const result: ParkingSpot[] = [];
  for (const r of rows) {
    const uid = r.unique_identifier;
    const lat = Number(r.latitude);
    const lon = Number(r.longitude);
    if (!uid || !Number.isFinite(lat) || !Number.isFinite(lon)) continue;

    const existing = bayCache.get(uid);
    if (existing) {
      result.push(existing);
      continue;
    }

    const restrictionRaw = (r.restriction_type || 'permit holders only').trim();
    const suspended = suspendedIds.has(uid);
    const spaces = r.parking_spaces ? parseInt(r.parking_spaces, 10) : undefined;
    const cashless = r.cashless_identifier && r.cashless_identifier !== 'N/A' ? r.cashless_identifier : undefined;
    const maxStay = r.maximum_stay && r.maximum_stay !== 'N/A' ? r.maximum_stay : undefined;
    const tariff = r.tariff && r.tariff !== 'N/A' ? r.tariff : undefined;

    const spot: ParkingSpot = {
      id: `camden-${uid}`,
      source: 'camden',
      category: suspended ? 'suspended' : mapCategory(restrictionRaw),
      name: r.road_name ? titleCase(r.road_name) : 'Camden Kerbside Bay',
      subtitle: titleCase(restrictionRaw),
      lat,
      lon,
      lineGeometry: safeParseLine(r.epsg_4326_geojson_geometry),
      spaces: Number.isFinite(spaces) ? spaces : undefined,
      restrictionRaw,
      timesOfOperation: (r.times_of_operation || '').trim(),
      maximumStay: maxStay,
      tariff,
      cashlessCode: cashless,
      cpz: r.controlled_parking_zone,
      postcode: r.postcode,
      suspended,
      suspensionNote: suspended ? 'This bay has an active Camden suspension today.' : undefined,
      lastUpdated: r.last_uploaded,
    };

    bayCache.set(uid, spot);
    result.push(spot);
  }

  return result;
}

export async function loadCamdenCpzs(): Promise<CpzZone[]> {
  if (cachedCpzs) return cachedCpzs;

  try {
    const params = new URLSearchParams({
      $select: 'identifier,controlled_parking_zone_code,controlled_parking_zone_name,control_monday_to_friday,control_saturday,location',
      $limit: '100',
    });
    const res = await fetch(`https://opendata.camden.gov.uk/resource/vf6e-iymu.json?${params}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const rows = (await res.json()) as CamdenCpzRow[];

    const zones: CpzZone[] = [];
    for (const r of rows) {
      const geometry = safeParsePolygon(r.location);
      if (!geometry) continue;
      const weekday = (r.control_monday_to_friday || '').trim();
      const sat = (r.control_saturday || '').trim();
      const scheduleParts: string[] = [];
      if (weekday && weekday.toLowerCase() !== 'none' && weekday.toLowerCase() !== 'n/a') {
        scheduleParts.push(`mon-fri ${weekday}`);
      }
      if (sat && sat.toLowerCase() !== 'none' && sat.toLowerCase() !== 'n/a') {
        scheduleParts.push(`sat ${sat}`);
      }
      zones.push({
        id: `cpz-${r.identifier || r.controlled_parking_zone_code}`,
        code: r.controlled_parking_zone_code || 'CPZ',
        name: r.controlled_parking_zone_name || r.controlled_parking_zone_code || 'Controlled Zone',
        weekdayHours: weekday || 'N/A',
        saturdayHours: sat || 'None',
        timesOfOperation: scheduleParts.join(', '),
        geometry,
      });
    }
    cachedCpzs = zones;
    return zones;
  } catch {
    return [];
  }
}
