import type { BBox, CpzZone, ParkingSpot } from '../types';

export interface AreaMeta {
  id: string;
  name: string;
  file: string;
  /** [south, west, north, east] */
  bbox: [number, number, number, number];
  streetCount: number;
  cpzCount: number;
  coverage: 'hd-bays' | 'street-cpz' | 'borough-cpz';
}

export interface AreaChunkData {
  id: string;
  name: string;
  spots: ParkingSpot[];
  suspensions?: ParkingSpot[];
  cpzZones?: CpzZone[];
}

let indexCache: AreaMeta[] | null = null;
const loadedChunks = new Map<string, AreaChunkData>();
const inflightChunks = new Map<string, Promise<AreaChunkData | null>>();

export async function loadAreasIndex(): Promise<AreaMeta[]> {
  if (indexCache) return indexCache;
  try {
    const res = await fetch('./data/areas/index.json');
    if (!res.ok) return [];
    const json = (await res.json()) as { areas?: AreaMeta[] };
    indexCache = json.areas ?? [];
    return indexCache;
  } catch {
    return [];
  }
}

export function bboxIntersects(a: BBox, b: [number, number, number, number]): boolean {
  const [south, west, north, east] = b;
  return !(a.east < west || a.west > east || a.north < south || a.south > north);
}

export function findIntersectingAreas(areas: AreaMeta[], bbox: BBox): AreaMeta[] {
  return areas.filter((a) => bboxIntersects(bbox, a.bbox));
}

export function isAreaLoaded(id: string): boolean {
  return loadedChunks.has(id);
}

export function getAllLoadedChunks(): AreaChunkData[] {
  return Array.from(loadedChunks.values());
}

async function fetchOneChunk(area: AreaMeta): Promise<AreaChunkData | null> {
  if (loadedChunks.has(area.id)) return loadedChunks.get(area.id)!;
  const existingPromise = inflightChunks.get(area.id);
  if (existingPromise) return existingPromise;

  const p = fetch(area.file)
    .then(async (res) => {
      if (!res.ok) return null;
      const chunk = (await res.json()) as AreaChunkData;
      loadedChunks.set(area.id, chunk);
      return chunk;
    })
    .catch(() => null)
    .finally(() => {
      inflightChunks.delete(area.id);
    });

  inflightChunks.set(area.id, p);
  return p;
}

/**
 * Loads ONLY the borough chunks overlapping `bbox` (capped to at most 4 chunks per search
 * so zooming out across all of London stays fast & light on mobile).
 */
export async function loadAreasForBBox(bbox: BBox): Promise<{
  matching: AreaMeta[];
  loadedNow: AreaChunkData[];
  tooWide: boolean;
}> {
  const areas = await loadAreasIndex();
  const matching = findIntersectingAreas(areas, bbox);
  if (matching.length > 4) {
    return { matching, loadedNow: [], tooWide: true };
  }

  const fetched = await Promise.all(matching.map((a) => fetchOneChunk(a)));
  const loadedNow = fetched.filter((c): c is AreaChunkData => c !== null);
  return { matching, loadedNow, tooWide: false };
}
