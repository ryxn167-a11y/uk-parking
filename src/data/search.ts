import type { SearchResult } from '../types';

export const QUICK_PLACES: SearchResult[] = [
  { label: 'Camden & Fitzrovia', sublabel: 'HD Kerbside · W1T / NW1', lat: 51.5245, lon: -0.1378, zoom: 16 },
  { label: "King's Cross", sublabel: 'HD Kerbside · N1C / WC1H', lat: 51.5308, lon: -0.1238, zoom: 15.8 },
  { label: 'Camden Town', sublabel: 'HD Kerbside · NW1', lat: 51.5392, lon: -0.1426, zoom: 16 },
  { label: 'Hampstead', sublabel: 'HD Kerbside · NW3', lat: 51.5565, lon: -0.178, zoom: 15.8 },
  { label: 'Central London', sublabel: 'London Overview · TfL + OSM', lat: 51.509, lon: -0.128, zoom: 13.5 },
  { label: 'Manchester', sublabel: 'UK-wide OSM · Car Parks & EV', lat: 53.4808, lon: -2.2426, zoom: 14.5 },
  { label: 'Edinburgh', sublabel: 'UK-wide OSM · Car Parks & EV', lat: 55.9533, lon: -3.1883, zoom: 14.5 },
];

const UK_POSTCODE_RE = /^[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}$/i;
const UK_OUTCODE_RE = /^[A-Z]{1,2}\d[A-Z\d]?$/i;

export async function searchUkLocation(query: string): Promise<SearchResult[]> {
  const q = query.trim();
  if (q.length < 2) return QUICK_PLACES.slice(0, 5);

  const results: SearchResult[] = [];
  const lower = q.toLowerCase();

  // Include quick preset matches first
  for (const preset of QUICK_PLACES) {
    if (preset.label.toLowerCase().includes(lower) || preset.sublabel.toLowerCase().includes(lower)) {
      results.push(preset);
    }
  }

  // 1. Exact UK postcode lookup
  if (UK_POSTCODE_RE.test(q)) {
    try {
      const res = await fetch(`https://api.postcodes.io/postcodes/${encodeURIComponent(q)}`);
      if (res.ok) {
        const json = (await res.json()) as {
          result?: { postcode: string; admin_district?: string; region?: string; latitude: number; longitude: number };
        };
        if (json.result) {
          results.unshift({
            label: json.result.postcode,
            sublabel: [json.result.admin_district, json.result.region].filter(Boolean).join(', '),
            lat: json.result.latitude,
            lon: json.result.longitude,
            zoom: 16.5,
          });
          return results.slice(0, 6);
        }
      }
    } catch {
      // Fall through to autocomplete / place search
    }
  }

  // 2. Outcode lookup (e.g. WC1H, NW1, SW1A, M1)
  if (UK_OUTCODE_RE.test(q)) {
    try {
      const res = await fetch(`https://api.postcodes.io/outcodes/${encodeURIComponent(q)}`);
      if (res.ok) {
        const json = (await res.json()) as {
          result?: { outcode: string; admin_district?: string[]; latitude: number; longitude: number };
        };
        if (json.result) {
          results.unshift({
            label: json.result.outcode,
            sublabel: (json.result.admin_district ?? []).slice(0, 2).join(', ') || 'UK Postcode Area',
            lat: json.result.latitude,
            lon: json.result.longitude,
            zoom: 15,
          });
        }
      }
    } catch {
      // Ignore
    }
  }

  // 3. UK Place name search via Postcodes.io /places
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
          zoom: 15,
        });
      }
    }
  } catch {
    // Ignore
  }

  // Deduplicate by label
  const seen = new Set<string>();
  return results.filter((r) => {
    const key = `${r.label.toLowerCase()}-${r.lat.toFixed(2)}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).slice(0, 6);
}
