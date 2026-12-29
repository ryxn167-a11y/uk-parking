import * as maplibregl from 'maplibre-gl';
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import 'maplibre-gl/dist/maplibre-gl.css';
import type { ActiveTimer, BBox, CpzZone, EvaluatedStatus, ParkingSpot } from '../types';
import { isCpzActive } from '../rules/timeParser';

maplibregl.setWorkerUrl(new URL(workerUrl, window.location.href).href);

export interface EvaluatedSpotEntry {
  spot: ParkingSpot;
  status: EvaluatedStatus;
  badge: string;
}

type FeatureCollection = Parameters<maplibregl.GeoJSONSource['setData']>[0];
type GeoFeature = Extract<FeatureCollection, { type: 'FeatureCollection' }>['features'][number];

const STATUS_COLORS: Record<EvaluatedStatus, string> = {
  free: '#16a34a',
  paid: '#d97706',
  restricted: '#dc2626',
  disabled: '#2563eb',
  ev: '#0d9488',
  suspended: '#991b1b',
  unknown: '#475569',
};

export class MapController {
  readonly map: maplibregl.Map;
  private ready = false;
  private pendingSync: (() => void) | null = null;
  private onSpotClick: (spotId: string, clicked?: { lat: number; lon: number }) => void;
  private onMoveEnd: (bbox: BBox, zoom: number) => void;
  private carMarker: maplibregl.Marker | null = null;
  private userMarker: maplibregl.Marker | null = null;
  private destMarker: maplibregl.Marker | null = null;
  private selectedId: string | null = null;
  private selectedPoint: { lat: number; lon: number } | null = null;

  constructor(
    container: HTMLElement,
    opts: {
      onSpotClick: (spotId: string, clicked?: { lat: number; lon: number }) => void;
      onMoveEnd: (bbox: BBox, zoom: number) => void;
    }
  ) {
    this.onSpotClick = opts.onSpotClick;
    this.onMoveEnd = opts.onMoveEnd;

    const rasterBasemapStyle: maplibregl.StyleSpecification = {
      version: 8,
      glyphs: 'https://tiles.openfreemap.org/fonts/{fontstack}/{range}.pbf',
      sources: {
        osm: {
          type: 'raster',
          tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
          tileSize: 256,
          attribution:
            '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors',
        },
      },
      layers: [
        {
          id: 'basemap-bg',
          type: 'background',
          paint: { 'background-color': '#eef2f6' },
        },
        {
          id: 'osm-streets',
          type: 'raster',
          source: 'osm',
          minzoom: 0,
          maxzoom: 19,
          paint: {
            'raster-saturation': -0.22,
            'raster-brightness-min': 0.05,
            'raster-contrast': -0.05,
          },
        },
      ],
    };

    this.map = new maplibregl.Map({
      container,
      style: rasterBasemapStyle,
      center: [-0.1378, 51.5245], // Fitzrovia / Camden HD Kerbside showcase
      zoom: 16.1,
      minZoom: 5.5,
      maxZoom: 19,
      attributionControl: false,
      canvasContextAttributes: { preserveDrawingBuffer: true },
    });

    this.map.addControl(new maplibregl.AttributionControl({ compact: true }), 'bottom-left');

    const initLayers = () => {
      if (this.ready) return;
      this.setupSourcesAndLayers();
      this.ready = true;
      if (this.pendingSync) {
        this.pendingSync();
        this.pendingSync = null;
      }
      this.emitViewport();
    };

    this.map.on('style.load', initLayers);
    this.map.on('load', initLayers);

    this.map.on('moveend', () => {
      if (this.ready) this.emitViewport();
    });
  }

  private emitViewport(): void {
    const b = this.map.getBounds();
    this.onMoveEnd(
      {
        south: b.getSouth(),
        west: b.getWest(),
        north: b.getNorth(),
        east: b.getEast(),
      },
      this.map.getZoom()
    );
  }

  private setupSourcesAndLayers(): void {
    // 1. CPZ Zone Polygons (toggled via CPZ Zones chip)
    this.map.addSource('cpz-zones', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] },
    });

    this.map.addLayer({
      id: 'cpz-fill',
      type: 'fill',
      source: 'cpz-zones',
      layout: { visibility: 'none' },
      paint: {
        'fill-color': ['case', ['get', 'active'], '#f59e0b', '#16a34a'],
        'fill-opacity': ['case', ['get', 'active'], 0.2, 0.18],
      },
    });

    this.map.addLayer({
      id: 'cpz-outline',
      type: 'line',
      source: 'cpz-zones',
      layout: { visibility: 'none' },
      paint: {
        'line-color': ['case', ['get', 'active'], '#b45309', '#15803d'],
        'line-width': 2.5,
        'line-dasharray': [3, 2],
      },
    });

    this.map.addLayer({
      id: 'cpz-labels',
      type: 'symbol',
      source: 'cpz-zones',
      layout: {
        visibility: 'none',
        'text-field': ['get', 'code'],
        'text-size': 13,
        'text-font': ['Noto Sans Bold'],
      },
      paint: {
        'text-color': ['case', ['get', 'active'], '#92400e', '#166534'],
        'text-halo-color': '#ffffff',
        'text-halo-width': 2,
      },
    });

    // 2. Kerbside Bay Lines (Camden HD)
    this.map.addSource('bay-lines', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] },
    });

    this.map.addLayer({
      id: 'bay-lines-casing',
      type: 'line',
      source: 'bay-lines',
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': '#ffffff',
        'line-width': ['interpolate', ['linear'], ['zoom'], 12.2, 4, 14, 6.5, 16, 9.5, 18, 13.5],
        'line-opacity': 0.94,
      },
    });

    this.map.addLayer({
      id: 'bay-lines-stroke',
      type: 'line',
      source: 'bay-lines',
      layout: { 'line-cap': 'round', 'line-join': 'round' },
      paint: {
        'line-color': ['get', 'color'],
        'line-width': ['interpolate', ['linear'], ['zoom'], 12.2, 2.2, 14, 4, 16, 6, 18, 9],
      },
    });

    // Wide transparent hit layer so tapping thin kerb lines on mobile is effortless
    this.map.addLayer({
      id: 'bay-lines-hit',
      type: 'line',
      source: 'bay-lines',
      layout: { 'line-cap': 'round' },
      paint: {
        'line-color': '#000000',
        'line-opacity': 0,
        'line-width': 24,
      },
    });

    // 3. Zoomed-out Bay Dots (separate layer so top-level zoom interpolation is valid in MapLibre)
    this.map.addSource('bay-dots', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] },
    });

    this.map.addLayer({
      id: 'bay-dots-circle',
      type: 'circle',
      source: 'bay-dots',
      paint: {
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 12, 3.5, 15, 5.5],
        'circle-color': ['get', 'color'],
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 1.5,
        'circle-opacity': 0.95,
      },
    });

    // 4. Prominent Point Markers (Car Parks, TfL, EV Chargers, Suspended Alerts, Selected Bay)
    this.map.addSource('spot-points', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: [] },
    });

    this.map.addLayer({
      id: 'spot-points-circle',
      type: 'circle',
      source: 'spot-points',
      paint: {
        'circle-radius': ['interpolate', ['linear'], ['zoom'], 10, 8, 14, 11, 17, 13],
        'circle-color': ['get', 'color'],
        'circle-stroke-color': '#ffffff',
        'circle-stroke-width': 2.5,
        'circle-opacity': 0.97,
      },
    });

    this.map.addLayer({
      id: 'spot-points-label',
      type: 'symbol',
      source: 'spot-points',
      layout: {
        'text-field': ['get', 'iconText'],
        'text-size': ['interpolate', ['linear'], ['zoom'], 10, 9, 14, 11, 17, 12],
        'text-font': ['Noto Sans Bold'],
        'text-allow-overlap': true,
      },
      paint: {
        'text-color': '#ffffff',
      },
    });

    // Click handlers for bays & points
    const handleClick = (e: maplibregl.MapLayerMouseEvent, fromLineLayer: boolean) => {
      const feature = e.features?.[0];
      const spotId = feature?.properties?.id as string | undefined;
      if (spotId) {
        const clicked =
          fromLineLayer && e.lngLat ? { lat: e.lngLat.lat, lon: e.lngLat.lng } : undefined;
        this.onSpotClick(spotId, clicked);
      }
    };

    for (const layerId of ['bay-lines-hit', 'bay-dots-circle', 'spot-points-circle']) {
      this.map.on('click', layerId, (e) => handleClick(e, layerId === 'bay-lines-hit'));
      this.map.on('mouseenter', layerId, () => {
        this.map.getCanvas().style.cursor = 'pointer';
      });
      this.map.on('mouseleave', layerId, () => {
        this.map.getCanvas().style.cursor = '';
      });
    }
  }

  updateSpots(
    entries: EvaluatedSpotEntry[],
    selectedId: string | null,
    selectedPoint: { lat: number; lon: number } | null = null
  ): void {
    this.selectedId = selectedId;
    this.selectedPoint = selectedPoint;
    const run = () => {
      const zoneLineFeatures: GeoFeature[] = [];
      const bayLineFeatures: GeoFeature[] = [];
      const selectedLineFeatures: GeoFeature[] = [];
      const bayDotFeatures: GeoFeature[] = [];
      const pointFeatures: GeoFeature[] = [];
      const zoom = this.map.getZoom();

      for (const { spot, status } of entries) {
        const color = STATUS_COLORS[status];
        const isSelected = spot.id === this.selectedId;
        const isStreet = spot.category === 'street-zone';
        const showAsLine = spot.lineGeometry && (isStreet ? zoom >= 12.0 : zoom >= 14.2);

        if (showAsLine) {
          const lineFeat: GeoFeature = {
            type: 'Feature',
            geometry: spot.lineGeometry as GeoFeature['geometry'],
            properties: {
              id: spot.id,
              status,
              color,
              selected: isSelected,
            },
          };
          if (isSelected) selectedLineFeatures.push(lineFeat);
          else if (isStreet) zoneLineFeatures.push(lineFeat);
          else bayLineFeatures.push(lineFeat);
          if (isSelected || status === 'suspended') {
            const markerLon = isSelected && this.selectedPoint ? this.selectedPoint.lon : spot.lon;
            const markerLat = isSelected && this.selectedPoint ? this.selectedPoint.lat : spot.lat;
            pointFeatures.push({
              type: 'Feature',
              geometry: { type: 'Point', coordinates: [markerLon, markerLat] },
              properties: {
                id: spot.id,
                color,
                selected: isSelected,
                iconText: status === 'suspended' ? '!' : 'P',
              },
            });
          }
        } else if (
          (spot.source === 'camden' || spot.source === 'dft-dtro' || isStreet) &&
          spot.category !== 'suspended' &&
          !isSelected
        ) {
          if (zoom >= 11.5) {
            bayDotFeatures.push({
              type: 'Feature',
              geometry: { type: 'Point', coordinates: [spot.lon, spot.lat] },
              properties: {
                id: spot.id,
                color,
              },
            });
          }
        } else {
          let iconText = 'P';
          if (status === 'suspended') iconText = '!';
          else if (spot.category === 'ev') iconText = 'EV';
          else if (spot.category === 'disabled') iconText = 'B';
          else if (spot.source === 'tfl') iconText = 'T';

          pointFeatures.push({
            type: 'Feature',
            geometry: { type: 'Point', coordinates: [spot.lon, spot.lat] },
            properties: {
              id: spot.id,
              color,
              selected: isSelected,
              iconText,
            },
          });
        }
      }

      const lineSrc = this.map.getSource('bay-lines') as maplibregl.GeoJSONSource | undefined;
      const dotSrc = this.map.getSource('bay-dots') as maplibregl.GeoJSONSource | undefined;
      const pointSrc = this.map.getSource('spot-points') as maplibregl.GeoJSONSource | undefined;
      const lineFeatures = [...zoneLineFeatures, ...bayLineFeatures, ...selectedLineFeatures];
      lineSrc?.setData({ type: 'FeatureCollection', features: lineFeatures });
      dotSrc?.setData({ type: 'FeatureCollection', features: bayDotFeatures });
      pointSrc?.setData({ type: 'FeatureCollection', features: pointFeatures });
    };

    if (!this.ready) {
      this.pendingSync = run;
    } else {
      run();
    }
  }

  updateCpzZones(zones: CpzZone[], start: Date, visible: boolean): void {
    if (!this.ready) return;
    const vis = visible ? 'visible' : 'none';
    for (const id of ['cpz-fill', 'cpz-outline', 'cpz-labels']) {
      if (this.map.getLayer(id)) {
        this.map.setLayoutProperty(id, 'visibility', vis);
      }
    }
    if (!visible) return;

    const features: GeoFeature[] = zones.map((z) => ({
      type: 'Feature',
      geometry: z.geometry as GeoFeature['geometry'],
      properties: {
        id: z.id,
        code: z.code,
        name: z.name,
        active: isCpzActive(z.timesOfOperation, start),
      },
    }));
    const src = this.map.getSource('cpz-zones') as maplibregl.GeoJSONSource | undefined;
    src?.setData({ type: 'FeatureCollection', features });
  }

  setParkedCarPin(timer: ActiveTimer | null, onClick?: () => void): void {
    if (this.carMarker) {
      this.carMarker.remove();
      this.carMarker = null;
    }
    if (!timer) return;

    const el = document.createElement('button');
    el.type = 'button';
    el.className = 'car-pin-marker';
    el.title = `Parked car: ${timer.label}`;
    el.innerHTML = `<span class="car-pin-pulse"></span><span class="car-pin-core">🚗</span>`;
    if (onClick)
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        onClick();
      });

    this.carMarker = new maplibregl.Marker({ element: el, anchor: 'center' })
      .setLngLat([timer.lon, timer.lat])
      .addTo(this.map);
  }

  setDestinationPin(dest: { lat: number; lon: number; label: string } | null): void {
    if (this.destMarker) {
      this.destMarker.remove();
      this.destMarker = null;
    }
    if (!dest) return;

    const el = document.createElement('div');
    el.className = 'dest-pin-marker';
    const labelSpan = document.createElement('span');
    labelSpan.className = 'dest-pin-label';
    labelSpan.textContent = dest.label;
    const dotSpan = document.createElement('span');
    dotSpan.className = 'dest-pin-dot';
    el.appendChild(labelSpan);
    el.appendChild(dotSpan);

    this.destMarker = new maplibregl.Marker({ element: el, anchor: 'bottom' })
      .setLngLat([dest.lon, dest.lat])
      .addTo(this.map);
  }

  setUserLocation(lat: number, lon: number): void {
    if (this.userMarker) {
      this.userMarker.setLngLat([lon, lat]);
      return;
    }
    const el = document.createElement('div');
    el.className = 'user-loc-marker';
    this.userMarker = new maplibregl.Marker({ element: el, anchor: 'center' })
      .setLngLat([lon, lat])
      .addTo(this.map);
  }

  flyTo(lat: number, lon: number, zoom = 16): void {
    this.map.flyTo({ center: [lon, lat], zoom, speed: 1.5, curve: 1.25 });
  }

  getCenter(): { lat: number; lon: number } {
    const c = this.map.getCenter();
    return { lat: c.lat, lon: c.lng };
  }
}
