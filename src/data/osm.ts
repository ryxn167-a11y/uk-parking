import type { BBox, ParkingCategory, ParkingSpot } from '../types';

interface OsmElement {
  type: 'node' | 'way' | 'relation';
  id: number;
  lat?: number;
  lon?: number;
  center?: { lat: number; lon: number };
  tags?: Record<string, string>;
}

const spotCache = new Map<string, ParkingSpot>();
const fetchedTiles = new Set<string>();

/** Quantise bbox into ~2.5km tiles so small pans reuse cached Overpass results. */
function tileKeyFor(bbox: BBox): string {
  const latMid = Math.round(((bbox.south + bbox.north) / 2) * 40);
  const lonMid = Math.round(((bbox.west + bbox.east) / 2) * 25);
  return `${latMid}:${lonMid}`;
}

function parseOsmFee(tags: Record<string, string>): 'yes' | 'no' | 'unknown' {
  const fee = (tags.fee || '').toLowerCase();
  if (fee === 'no' || fee === 'free') return 'no';
  if (fee === 'yes' || fee === 'interval' || tags['charge']) return 'yes';
  return 'unknown';
}

export function getCachedOsmSpotsInBox(bbox: BBox): ParkingSpot[] {
  const out: ParkingSpot[] = [];
  for (const s of spotCache.values()) {
    if (s.lat >= bbox.south && s.lat <= bbox.north && s.lon >= bbox.west && s.lon <= bbox.east) {
      out.push(s);
    }
  }
  return out;
}

export async function fetchOsmParking(bbox: BBox, signal?: AbortSignal): Promise<ParkingSpot[]> {
  // Clamp huge viewports so Overpass stays fast and respectful
  const latSpan = bbox.north - bbox.south;
  const lonSpan = bbox.east - bbox.west;
  if (latSpan > 0.08 || lonSpan > 0.12) {
    return getCachedOsmSpotsInBox(bbox);
  }

  const tKey = tileKeyFor(bbox);
  if (fetchedTiles.has(tKey)) {
    return getCachedOsmSpotsInBox(bbox);
  }

  const s = bbox.south.toFixed(4);
  const w = bbox.west.toFixed(4);
  const n = bbox.north.toFixed(4);
  const e = bbox.east.toFixed(4);

  const query = `[out:json][timeout:8];(
    nwr["amenity"="parking"]["access"!="private"]["access"!="no"]["parking"!="private"](${s},${w},${n},${e});
    nwr["amenity"="charging_station"]["access"!="private"](${s},${w},${n},${e});
  );out center 80;`;

  try {
    const res = await fetch('https://overpass.private.coffee/api/interpreter', {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8' },
      body: `data=${encodeURIComponent(query)}`,
      signal,
    });
    if (!res.ok) throw new Error(`Overpass HTTP ${res.status}`);
    const payload = (await res.json()) as { elements?: OsmElement[] };

    for (const el of payload.elements ?? []) {
      const lat = el.lat ?? el.center?.lat;
      const lon = el.lon ?? el.center?.lon;
      const tags = el.tags ?? {};
      if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;

      const id = `osm-${el.type}-${el.id}`;
      if (spotCache.has(id)) continue;

      const isEv = tags.amenity === 'charging_station';
      const isDisabledOnly = tags.disabled === 'only' || tags.capacity === 'disabled';
      const category: ParkingCategory = isEv ? 'ev' : isDisabledOnly ? 'disabled' : 'car-park';

      const operator = tags.operator || tags.brand || tags.network || '';
      const parkingKind = tags.parking ? tags.parking.replace(/_/g, ' ') : '';
      const defaultName = isEv
        ? operator
          ? `${operator} EV Charger`
          : 'EV Charging Station'
        : tags.name || (operator ? `${operator} Car Park` : 'Public Car Park');

      const subtitleParts: string[] = [];
      if (isEv) {
        if (operator) subtitleParts.push(operator);
        if (tags['socket:type2:output']) subtitleParts.push(tags['socket:type2:output']);
        else if (tags['socket:type2_combo:output']) subtitleParts.push(`CCS ${tags['socket:type2_combo:output']}`);
        if (subtitleParts.length === 0) subtitleParts.push('Public EV Charging');
      } else {
        if (operator) subtitleParts.push(operator);
        if (parkingKind) subtitleParts.push(parkingKind);
        if (subtitleParts.length === 0) subtitleParts.push('OpenStreetMap Car Park');
      }

      const capNum = tags.capacity ? parseInt(tags.capacity, 10) : undefined;
      const fee = parseOsmFee(tags);

      spotCache.set(id, {
        id,
        source: 'osm',
        category,
        name: defaultName,
        subtitle: subtitleParts.join(' · '),
        lat: lat as number,
        lon: lon as number,
        spaces: Number.isFinite(capNum) ? capNum : undefined,
        restrictionRaw: isEv ? 'electric vehicle recharging' : isDisabledOnly ? 'disabled (blue badge)' : 'off-street car park',
        timesOfOperation: tags.opening_hours || (isEv ? '24/7' : ''),
        maximumStay: tags.maxstay || undefined,
        tariff: tags.charge || (fee === 'no' ? 'Free' : undefined),
        fee,
      });
    }

    fetchedTiles.add(tKey);
  } catch {
    // Gracefully return whatever is cached if Overpass times out or aborts
  }

  return getCachedOsmSpotsInBox(bbox);
}
