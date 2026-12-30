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
let dtroIndexCache: AreaMeta[] | null = null;
let overridesCache: Record<string, Partial<ParkingSpot>> | null = null;
const loadedChunks = new Map<string, AreaChunkData>();
const loadedDtroChunks = new Map<string, AreaChunkData>();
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

export async function loadDtroIndex(): Promise<AreaMeta[]> {
  if (dtroIndexCache) return dtroIndexCache;
  try {
    const res = await fetch('./data/dtro/index.json');
    if (!res.ok) return [];
    const json = (await res.json()) as { areas?: AreaMeta[] };
    dtroIndexCache = json.areas ?? [];
    return dtroIndexCache;
  } catch {
    return [];
  }
}

export async function loadStreetOverrides(): Promise<Record<string, Partial<ParkingSpot>>> {
  if (overridesCache) return overridesCache;
  try {
    const res = await fetch('./data/overrides.json');
    if (!res.ok) return {};
    const json = (await res.json()) as { overrides?: Record<string, Partial<ParkingSpot>> };
    overridesCache = json.overrides ?? {};
    return overridesCache;
  } catch {
    return {};
  }
}

export function bboxIntersects(a: BBox, b: [number, number, number, number]): boolean {
  const [south, west, north, east] = b;
  return !(a.east < west || a.west > east || a.north < south || a.south > north);
}

export function findIntersectingAreas(areas: AreaMeta[], bbox: BBox): AreaMeta[] {
  return areas.filter((a) => bboxIntersects(bbox, a.bbox));
}

export function findIntersectingDtroAreas(dtroAreas: AreaMeta[], bbox: BBox): AreaMeta[] {
  return dtroAreas.filter((a) => bboxIntersects(bbox, a.bbox));
}

export function isAreaLoaded(id: string): boolean {
  return loadedChunks.has(id);
}

export function isDtroAreaLoaded(id: string): boolean {
  return loadedDtroChunks.has(id);
}

export function getAllLoadedChunks(): AreaChunkData[] {
  return Array.from(loadedChunks.values());
}

export function getAllLoadedDtroChunks(): AreaChunkData[] {
  return Array.from(loadedDtroChunks.values());
}

async function fetchOneChunk(
  area: AreaMeta,
  targetCache: Map<string, AreaChunkData>,
  keyPrefix: string
): Promise<AreaChunkData | null> {
  if (targetCache.has(area.id)) return targetCache.get(area.id)!;
  const inflightKey = `${keyPrefix}:${area.id}`;
  const existingPromise = inflightChunks.get(inflightKey);
  if (existingPromise) return existingPromise;

  const p = fetch(area.file)
    .then(async (res) => {
      if (!res.ok) return null;
      const chunk = (await res.json()) as AreaChunkData;
      targetCache.set(area.id, chunk);
      return chunk;
    })
    .catch(() => null)
    .finally(() => {
      inflightChunks.delete(inflightKey);
    });

  inflightChunks.set(inflightKey, p);
  return p;
}

function sortByCenterDistance(areas: AreaMeta[], bbox: BBox): AreaMeta[] {
  const centerLat = (bbox.south + bbox.north) / 2;
  const centerLon = (bbox.west + bbox.east) / 2;
  return areas.sort((a, b) => {
    const aLat = (a.bbox[0] + a.bbox[2]) / 2;
    const aLon = (a.bbox[1] + a.bbox[3]) / 2;
    const bLat = (b.bbox[0] + b.bbox[2]) / 2;
    const bLon = (b.bbox[1] + b.bbox[3]) / 2;
    const aDist = (aLat - centerLat) ** 2 + (aLon - centerLon) ** 2;
    const bDist = (bLat - centerLat) ** 2 + (bLon - centerLon) ** 2;
    return aDist - bDist;
  });
}

/**
 * Loads ONLY the authority chunks/tiles AND DfT D-TRO tiles overlapping `bbox`
 * (capped to at most 10 council chunks + 10 D-TRO tiles per search so mobile stays fast).
 */
export async function loadAreasForBBox(bbox: BBox): Promise<{
  matching: AreaMeta[];
  loadedNow: AreaChunkData[];
  dtroMatching: AreaMeta[];
  dtroLoadedNow: AreaChunkData[];
  tooWide: boolean;
}> {
  const [areas, dtroAreas] = await Promise.all([loadAreasIndex(), loadDtroIndex()]);
  const matching = sortByCenterDistance(findIntersectingAreas(areas, bbox), bbox);
  const dtroMatching = sortByCenterDistance(findIntersectingDtroAreas(dtroAreas, bbox), bbox);

  if (matching.length > 10) {
    return { matching, loadedNow: [], dtroMatching, dtroLoadedNow: [], tooWide: true };
  }

  const dtroToFetch = dtroMatching.slice(0, 12);
  const [fetchedCouncil, fetchedDtro] = await Promise.all([
    Promise.all(matching.map((a) => fetchOneChunk(a, loadedChunks, 'council'))),
    Promise.all(dtroToFetch.map((a) => fetchOneChunk(a, loadedDtroChunks, 'dtro'))),
  ]);
  const loadedNow = fetchedCouncil.filter((c): c is AreaChunkData => c !== null);
  const dtroLoadedNow = fetchedDtro.filter((c): c is AreaChunkData => c !== null);
  return { matching, loadedNow, dtroMatching, dtroLoadedNow, tooWide: false };
}
