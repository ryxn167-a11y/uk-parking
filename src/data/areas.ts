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
 * Loads ONLY the authority chunks/tiles overlapping `bbox` (capped to at most 10 chunks per search
 * so multi-borough boundaries and tiled UK counties load seamlessly while keeping mobile fast).
 */
export async function loadAreasForBBox(bbox: BBox): Promise<{
  matching: AreaMeta[];
  loadedNow: AreaChunkData[];
  tooWide: boolean;
}> {
  const areas = await loadAreasIndex();
  const centerLat = (bbox.south + bbox.north) / 2;
  const centerLon = (bbox.west + bbox.east) / 2;
  const matching = findIntersectingAreas(areas, bbox).sort((a, b) => {
    const aLat = (a.bbox[0] + a.bbox[2]) / 2;
    const aLon = (a.bbox[1] + a.bbox[3]) / 2;
    const bLat = (b.bbox[0] + b.bbox[2]) / 2;
    const bLon = (b.bbox[1] + b.bbox[3]) / 2;
    const aDist = (aLat - centerLat) ** 2 + (aLon - centerLon) ** 2;
    const bDist = (bLat - centerLat) ** 2 + (bLon - centerLon) ** 2;
    return aDist - bDist;
  });

  if (matching.length > 10) {
    return { matching, loadedNow: [], tooWide: true };
  }

  const fetched = await Promise.all(matching.map((a) => fetchOneChunk(a)));
  const loadedNow = fetched.filter((c): c is AreaChunkData => c !== null);
  return { matching, loadedNow, tooWide: false };
}
