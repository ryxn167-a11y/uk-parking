import type { SearchResult } from '../types';

export const QUICK_PLACES: SearchResult[] = [
  { label: 'Richmond Town Centre', sublabel: 'Street-by-Street · TW9', lat: 51.4613, lon: -0.3037, zoom: 15.4 },
  { label: 'Gunnersbury Park', sublabel: 'Street-by-Street · Ealing / Hounslow · W3 / TW8', lat: 51.496, lon: -0.2903, zoom: 15.2 },
  { label: 'Kew Gardens / South Kew', sublabel: 'Street-by-Street · TW9', lat: 51.477, lon: -0.2855, zoom: 15.4 },
  { label: 'Kingston upon Thames', sublabel: 'Street-by-Street · KT1', lat: 51.4123, lon: -0.3007, zoom: 15.2 },
  { label: 'Wimbledon (Merton)', sublabel: 'Street-by-Street · SW19', lat: 51.4214, lon: -0.2064, zoom: 15.2 },
  { label: 'Hammersmith & Fulham', sublabel: 'Street-by-Street · W6', lat: 51.4927, lon: -0.2239, zoom: 15.2 },
  { label: 'Camden & Fitzrovia', sublabel: 'HD Kerbside Bays · W1T / NW1', lat: 51.5245, lon: -0.1378, zoom: 16 },
  { label: 'Brixton (Lambeth)', sublabel: 'Street-by-Street · SW2 / SW9', lat: 51.4613, lon: -0.1156, zoom: 15.2 },
];

const UK_POSTCODE_RE = /^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$/i;
const UK_OUTCODE_RE = /^[A-Z]{1,2}\d[A-Z\d]?$/i;
const UK_BBOX = '-8.65,49.84,1.77,60.86';

interface PhotonFeature {
  geometry?: { coordinates?: [number, number] };
  properties?: {
    name?: string;
    street?: string;
    housenumber?: string;
    district?: string;
    locality?: string;
    city?: string;
    county?: string;
    postcode?: string;
    osm_value?: string;
    countrycode?: string;
  };
}

function formatPhotonResult(f: PhotonFeature): SearchResult | null {
  const coords = f.geometry?.coordinates;
  const p = f.properties;
  if (!coords || coords.length < 2 || !p) return null;
  if (p.countrycode && p.countrycode.toUpperCase() !== 'GB') return null;

  const title =
    p.name ||
    [p.housenumber, p.street].filter(Boolean).join(' ') ||
    p.postcode ||
    p.city;
  if (!title) return null;

  const subParts = [
    p.street && p.street !== title ? p.street : null,
    p.locality || p.district,
    p.city && p.city !== title ? p.city : p.county,
    p.postcode,
  ].filter(Boolean);

  return {
    label: title,
    sublabel: subParts.slice(0, 3).join(' · ') || 'United Kingdom',
    lat: coords[1],
    lon: coords[0],
    zoom: p.street || p.osm_value === 'park' ? 15.8 : 15.3,
  };
}

export async function searchUkLocation(
  query: string,
  bias?: { lat: number; lon: number }
): Promise<SearchResult[]> {
  const q = query.trim();
  if (q.length < 2) return QUICK_PLACES;

  const results: SearchResult[] = [];
  const lower = q.toLowerCase();

  // 1. Exact UK postcode lookup via Postcodes.io
  if (UK_POSTCODE_RE.test(q)) {
    try {
      const res = await fetch(`https://api.postcodes.io/postcodes/${encodeURIComponent(q)}`);
      if (res.ok) {
        const json = (await res.json()) as {
          result?: { postcode: string; admin_district?: string; region?: string; latitude: number; longitude: number };
        };
        if (json.result) {
          results.push({
            label: json.result.postcode,
            sublabel: [json.result.admin_district, json.result.region].filter(Boolean).join(', '),
            lat: json.result.latitude,
            lon: json.result.longitude,
            zoom: 16.4,
          });
        }
      }
    } catch {
      // Fall through to Photon
    }
  }

  // 2. Outcode lookup (e.g. TW9, W4, NW1, SW14)
  if (UK_OUTCODE_RE.test(q)) {
    try {
      const res = await fetch(`https://api.postcodes.io/outcodes/${encodeURIComponent(q)}`);
      if (res.ok) {
        const json = (await res.json()) as {
          result?: { outcode: string; admin_district?: string[]; latitude: number; longitude: number };
        };
        if (json.result) {
          results.push({
            label: json.result.outcode,
            sublabel: (json.result.admin_district ?? []).slice(0, 2).join(', ') || 'UK Postcode Area',
            lat: json.result.latitude,
            lon: json.result.longitude,
            zoom: 15.2,
          });
        }
      }
    } catch {
      // Ignore
    }
  }

  // 3. Google Maps-style POI, park, station, street & landmark search via Photon (OpenStreetMap)
  try {
    const params = new URLSearchParams({
      q,
      limit: '7',
      bbox: UK_BBOX,
      lang: 'en',
    });
    if (bias) {
      params.set('lat', bias.lat.toFixed(4));
      params.set('lon', bias.lon.toFixed(4));
    }
    const res = await fetch(`https://photon.komoot.io/api/?${params}`);
    if (res.ok) {
      const json = (await res.json()) as { features?: PhotonFeature[] };
      for (const feat of json.features ?? []) {
        const item = formatPhotonResult(feat);
        if (item) results.push(item);
      }
    }
  } catch {
    // Fallback to Postcodes.io places if Photon is temporarily unavailable
    try {
      const res = await fetch(`https://api.postcodes.io/places?q=${encodeURIComponent(q)}&limit=5`);
      if (res.ok) {
        const json = (await res.json()) as {
          result?: Array<{
            name_1: string;
            county_unitary?: string;
            region?: string;
            outcode?: string;
            latitude: number;
            longitude: number;
          }>;
        };
        for (const place of json.result ?? []) {
          if (!Number.isFinite(place.latitude) || !Number.isFinite(place.longitude)) continue;
          results.push({
            label: place.name_1,
            sublabel: [place.outcode, place.county_unitary || place.region].filter(Boolean).join(' · '),
            lat: place.latitude,
            lon: place.longitude,
            zoom: 15.2,
          });
        }
      }
    } catch {
      // Ignore
    }
  }

const UK_CITY_PRESETS: SearchResult[] = [
  { label: 'Portsmouth', sublabel: 'Street-by-Street · Hampshire Coast · PO1', lat: 50.7989, lon: -1.0912, zoom: 15.2 },
  { label: 'Bristol', sublabel: 'Street-by-Street + RPZ · BS1', lat: 51.4545, lon: -2.5879, zoom: 15.2 },
  { label: 'Oxford', sublabel: 'Street-by-Street · Oxfordshire · OX1', lat: 51.752, lon: -1.2577, zoom: 15.2 },
  { label: 'Manchester', sublabel: 'Street-by-Street · M1', lat: 53.4808, lon: -2.2426, zoom: 15.2 },
  { label: 'Leeds', sublabel: 'Street-by-Street · LS1', lat: 53.7997, lon: -1.5492, zoom: 15.2 },
  { label: 'Cardiff', sublabel: 'Street-by-Street · Wales · CF10', lat: 51.4816, lon: -3.1791, zoom: 15.2 },
  { label: 'York', sublabel: 'Street-by-Street · YO1', lat: 53.9591, lon: -1.0815, zoom: 15.2 },
  { label: 'Newcastle upon Tyne', sublabel: 'Street-by-Street · NE1', lat: 54.9783, lon: -1.6178, zoom: 15.2 },
  { label: 'Bournemouth', sublabel: 'Street-by-Street · BCP · BH1', lat: 50.7192, lon: -1.8808, zoom: 15.2 },
  { label: 'Plymouth', sublabel: 'Street-by-Street · PL1', lat: 50.3755, lon: -4.1427, zoom: 15.2 },
  { label: 'Winchester', sublabel: 'Street-by-Street · Hampshire · SO23', lat: 51.0632, lon: -1.308, zoom: 15.2 },
  { label: 'Canterbury', sublabel: 'Street-by-Street · Kent · CT1', lat: 51.2802, lon: 1.0789, zoom: 15.2 },
  { label: 'Guildford', sublabel: 'Street-by-Street · Surrey · GU1', lat: 51.2362, lon: -0.5704, zoom: 15.2 },
  { label: 'Brighton', sublabel: 'Car Parks & EV · East Sussex · BN1', lat: 50.8225, lon: -0.1372, zoom: 15.0 },
  { label: 'Edinburgh', sublabel: 'Car Parks & EV · Scotland · EH1', lat: 55.9533, lon: -3.1883, zoom: 15.0 },
];

  // Include matching quick & UK city presets if not already covered
  for (const preset of [...QUICK_PLACES, ...UK_CITY_PRESETS]) {
    if (preset.label.toLowerCase().includes(lower) || preset.sublabel.toLowerCase().includes(lower)) {
      results.push(preset);
    }
  }

  // Deduplicate by normalized label + approximate location
  const seen = new Set<string>();
  return results
    .filter((r) => {
      const key = `${r.label.toLowerCase()}-${r.lat.toFixed(2)}-${r.lon.toFixed(2)}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
    .slice(0, 7);
}
