export type ParkingSource = 'camden' | 'richmond' | 'tfl' | 'osm';

export type ParkingCategory =
  | 'on-street'
  | 'street-zone'
  | 'car-park'
  | 'ev'
  | 'disabled'
  | 'motorcycle'
  | 'loading'
  | 'suspended';

export type EvaluatedStatus =
  | 'free'
  | 'paid'
  | 'restricted'
  | 'disabled'
  | 'ev'
  | 'suspended'
  | 'unknown';

export type FilterKey =
  | 'all'
  | 'free'
  | 'paid'
  | 'car-park'
  | 'ev'
  | 'disabled';

export interface GeoLineGeometry {
  type: 'LineString' | 'MultiLineString';
  coordinates: number[][] | number[][][];
}

export interface GeoPolygonGeometry {
  type: 'Polygon' | 'MultiPolygon';
  coordinates: number[][][] | number[][][][];
}

export interface ParkingSpot {
  id: string;
  source: ParkingSource;
  category: ParkingCategory;
  name: string;
  subtitle: string;
  lat: number;
  lon: number;
  lineGeometry?: GeoLineGeometry;
  spaces?: number;
  restrictionRaw: string;
  timesOfOperation: string;
  maximumStay?: string;
  tariff?: string;
  cashlessCode?: string;
  cpz?: string;
  postcode?: string;
  fee?: 'yes' | 'no' | 'unknown';
  bankHolidayFree?: boolean;
  suspended?: boolean;
  suspensionNote?: string;
  lastUpdated?: string;
}

export interface CpzZone {
  id: string;
  code: string;
  name: string;
  weekdayHours: string;
  saturdayHours: string;
  timesOfOperation: string;
  geometry: GeoPolygonGeometry;
}

export interface TimeQuery {
  start: Date;
  durationMins: number;
}

export interface EvaluationResult {
  status: EvaluatedStatus;
  badge: string;
  headline: string;
  detail: string;
  freeUntil?: Date;
  restrictionEndsAt?: Date;
  isBankHoliday: boolean;
  bankHolidayName?: string;
}

export interface ActiveTimer {
  id: string;
  spotId?: string;
  label: string;
  lat: number;
  lon: number;
  startedAt: number;
  expiresAt: number;
  note: string;
  cashlessCode?: string;
}

export interface SearchResult {
  label: string;
  sublabel: string;
  lat: number;
  lon: number;
  zoom?: number;
}

export interface BBox {
  south: number;
  west: number;
  north: number;
  east: number;
}
