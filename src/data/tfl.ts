import type { ParkingSpot } from '../types';

const STORAGE_KEY = 'uk-parking:tfl-carparks:v1';
const TTL_MS = 24 * 60 * 60 * 1000;

interface TflAdditionalProp {
  key: string;
  value: string;
}

interface TflPlace {
  id: string;
  commonName: string;
  lat: number;
  lon: number;
  additionalProperties?: TflAdditionalProp[];
}

let memoryCache: ParkingSpot[] | null = null;

export async function loadTflCarParks(): Promise<ParkingSpot[]> {
  if (memoryCache) return memoryCache;

  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as { fetchedAt: number; spots: ParkingSpot[] };
      if (Date.now() - parsed.fetchedAt < TTL_MS && Array.isArray(parsed.spots)) {
        memoryCache = parsed.spots;
        return parsed.spots;
      }
    }
  } catch {
    // Ignore storage errors
  }

  try {
    const res = await fetch('https://api.tfl.gov.uk/Place/Type/CarPark');
    if (!res.ok) throw new Error(`TfL HTTP ${res.status}`);
    const data = (await res.json()) as TflPlace[];

    const spots: ParkingSpot[] = data
      .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
      .map((p) => {
        const props = new Map<string, string>();
        for (const prop of p.additionalProperties ?? []) {
          props.set(prop.key, prop.value);
        }

        const spacesRaw = props.get('NumberOfSpaces');
        const spaces = spacesRaw ? parseInt(spacesRaw, 10) : undefined;
        const postcode = props.get('PostCode');
        const hours = props.get('OpeningHours');
        const payCode = props.get('SmartParkingLocationCode');
        const addrParts = [props.get('Address1'), props.get('Address2'), props.get('Address3')].filter(Boolean);

        return {
          id: `tfl-${p.id}`,
          source: 'tfl',
          category: 'car-park',
          name: p.commonName,
          subtitle: addrParts.length > 0 ? `TfL Station Car Park · ${addrParts[0]}` : 'TfL Station Car Park',
          lat: p.lat,
          lon: p.lon,
          spaces: Number.isFinite(spaces) ? spaces : undefined,
          restrictionRaw: 'tfl off-street car park',
          timesOfOperation: hours || 'Daily',
          cashlessCode: payCode && payCode !== '0' ? payCode : undefined,
          postcode: postcode || undefined,
          fee: 'yes',
          tariff: 'TfL / Saba station car park tariff (check signage or RingGo/PayByPhone).',
        };
      });

    memoryCache = spots;
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({ fetchedAt: Date.now(), spots }));
    } catch {
      // Ignore quota errors
    }
    return spots;
  } catch {
    return [];
  }
}
