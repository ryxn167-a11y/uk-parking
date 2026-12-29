import './styles.css';
import type { ActiveTimer, BBox, CpzZone, EvaluationResult, FilterKey, ParkingSpot, SearchResult } from './types';
import { loadUkBankHolidays } from './data/bankHolidays';
import { fetchCamdenBays, intersectsCamden, loadCamdenSuspensions } from './data/camden';
import { loadTflCarParks } from './data/tfl';
import { fetchOsmParking } from './data/osm';
import { QUICK_PLACES, searchUkLocation } from './data/search';
import {
  findIntersectingAreas,
  findIntersectingDtroAreas,
  getAllLoadedChunks,
  getAllLoadedDtroChunks,
  isAreaLoaded,
  isDtroAreaLoaded,
  loadAreasForBBox,
  loadAreasIndex,
  loadDtroIndex,
  loadStreetOverrides,
} from './data/areas';
import type { AreaMeta } from './data/areas';
import { evaluateSpot } from './rules/timeParser';
import { MapController } from './ui/mapController';
import type { EvaluatedSpotEntry } from './ui/mapController';
import { TimeSliderController } from './ui/timeSlider';
import { renderDetailSheet } from './ui/sheet';
import { formatCountdown, loadSavedTimer, renderTimerSheet, saveTimer } from './ui/timer';
import type { TimerDraft } from './ui/timer';
import { snapPointToGeometry, type GoogleMapsLinks, type LatLon } from './utils/navigation';

const state = {
  areasIndex: [] as AreaMeta[],
  dtroIndex: [] as AreaMeta[],
  spotOverrides: {} as Record<string, Partial<ParkingSpot>>,
  bankHolidays: new Map<string, string>(),
  cpzZones: [] as CpzZone[],
  cpzVisible: false,
  tflSpots: [] as ParkingSpot[],
  camdenLiveSpots: [] as ParkingSpot[],
  camdenSuspensions: [] as ParkingSpot[],
  osmSpots: [] as ParkingSpot[],
  allSpotsById: new Map<string, ParkingSpot>(),
  lastEvalById: new Map<string, EvaluationResult>(),
  activeFilter: 'all' as FilterKey,
  selectedSpotId: null as string | null,
  selectedPoint: null as LatLon | null,
  destination: null as { lat: number; lon: number; label: string } | null,
  activeTimer: loadSavedTimer() as ActiveTimer | null,
  timerDraft: null as TimerDraft | null,
  lastBBox: null as BBox | null,
  lastZoom: 14.8,
  lastSearchedCenter: null as { lat: number; lon: number } | null,
  autoSearchNextMove: true,
};

const statusTextEl = document.getElementById('status-text')!;
const statusSpinnerEl = document.getElementById('status-spinner')!;
const uncoveredBannerEl = document.getElementById('uncovered-banner')!;
const searchAreaBtnEl = document.getElementById('search-area-btn') as HTMLButtonElement;
const searchAreaLabelEl = document.getElementById('search-area-label')!;
const backdropEl = document.getElementById('sheet-backdrop')!;
const detailSheetEl = document.getElementById('detail-sheet')!;
const detailContentEl = document.getElementById('detail-sheet-content')!;
const timerSheetEl = document.getElementById('timer-sheet')!;
const timerContentEl = document.getElementById('timer-sheet-content')!;
const timeDockEl = document.getElementById('time-dock')!;
const activeTimerPillEl = document.getElementById('active-timer-pill')!;
const activeTimerPillTextEl = document.getElementById('active-timer-pill-text')!;
const timerFabDotEl = document.getElementById('timer-fab-dot')!;
const toastEl = document.getElementById('toast')!;

let viewportAbort: AbortController | null = null;
let toastTimer: number | null = null;
let currentSearchItems: SearchResult[] = QUICK_PLACES;

function showToast(message: string): void {
  toastEl.textContent = message;
  toastEl.classList.remove('hidden');
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toastEl.classList.add('hidden'), 3200);
}

async function shareParkingLocation(links: GoogleMapsLinks): Promise<void> {
  if (typeof navigator !== 'undefined' && typeof navigator.share === 'function') {
    try {
      await navigator.share({
        title: links.shareTitle,
        text: links.shareText,
        url: links.openPinUrl,
      });
      showToast('Location shared');
      return;
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
    }
  }

  const clipPayload = `${links.shareTitle}\n${links.openPinUrl}`;
  try {
    await navigator.clipboard.writeText(clipPayload);
    showToast(`Copied Google Maps link (${links.coordText})`);
  } catch {
    showToast(`Pin: ${links.coordText}`);
  }
}

function setStatus(text: string, loading = false): void {
  statusTextEl.textContent = text;
  statusSpinnerEl.classList.toggle('hidden', !loading);
}

function setUncoveredNotice(show: boolean): void {
  uncoveredBannerEl.classList.toggle('hidden', !show);
}

function hideSearchAreaPrompt(): void {
  searchAreaBtnEl.classList.add('hidden');
}

function showSearchAreaPrompt(bbox: BBox): void {
  const matching = findIntersectingAreas(state.areasIndex, bbox);
  const unloaded = matching.filter((a) => !isAreaLoaded(a.id));
  const unloadedDtro = findIntersectingDtroAreas(state.dtroIndex, bbox).filter(
    (a) => !isDtroAreaLoaded(a.id)
  );
  const uniqueNames = Array.from(new Set(unloaded.map((a) => a.name)));
  if (uniqueNames.length === 1) {
    searchAreaLabelEl.textContent = `Search ${uniqueNames[0]}`;
  } else if (uniqueNames.length > 1 && uniqueNames.length <= 3) {
    searchAreaLabelEl.textContent = `Search this area (${uniqueNames.length} councils)`;
  } else if (unloadedDtro.length > 0) {
    searchAreaLabelEl.textContent = 'Search D-TRO area';
  } else {
    searchAreaLabelEl.textContent = 'Search this area';
  }
  searchAreaBtnEl.classList.remove('hidden');
}

function closeAllSheets(): void {
  state.selectedSpotId = null;
  state.selectedPoint = null;
  detailSheetEl.classList.add('hidden');
  detailSheetEl.setAttribute('aria-hidden', 'true');
  timerSheetEl.classList.add('hidden');
  timerSheetEl.setAttribute('aria-hidden', 'true');
  backdropEl.classList.add('hidden');
  timeDockEl.classList.remove('dock-hidden');
  recomputeAndRenderMap();
}

function renderCurrentDetailSheet(spot: ParkingSpot, evaluation: EvaluationResult): void {
  renderDetailSheet(
    detailContentEl,
    spot,
    evaluation,
    {
      onClose: closeAllSheets,
      onParkHere: (selectedSpot, ev, point) => {
        state.timerDraft = {
          spotId: selectedSpot.id,
          label: selectedSpot.name,
          lat: point.lat,
          lon: point.lon,
          suggestedEndAt: ev.freeUntil,
          cashlessCode: selectedSpot.cashlessCode,
        };
        openTimerSheet();
      },
      onCopyCode: (code) => {
        navigator.clipboard?.writeText(code).catch(() => undefined);
        showToast(`Copied pay-by-phone code: ${code}`);
      },
      onShareLocation: (links) => {
        void shareParkingLocation(links);
      },
      onGoogleMapsOpened: (mode, name) => {
        showToast(
          mode === 'drive'
            ? `Launching Google Maps drive to ${name}`
            : `Opening ${name} in Google Maps (saved to Recents)`
        );
      },
    },
    {
      targetPoint: state.selectedPoint,
      destination: state.destination,
    }
  );
}

function openDetailSheet(spotId: string, clicked?: LatLon): void {
  const spot = state.allSpotsById.get(spotId);
  if (!spot) return;

  state.selectedSpotId = spotId;
  state.selectedPoint = snapPointToGeometry(clicked, spot.lineGeometry, {
    lat: spot.lat,
    lon: spot.lon,
  });

  const evaluation = evaluateSpot(spot, timeSlider.getQuery(), state.bankHolidays);
  state.lastEvalById.set(spotId, evaluation);

  timerSheetEl.classList.add('hidden');
  timerSheetEl.setAttribute('aria-hidden', 'true');
  detailSheetEl.classList.remove('hidden');
  detailSheetEl.setAttribute('aria-hidden', 'false');
  backdropEl.classList.remove('hidden');
  timeDockEl.classList.add('dock-hidden');

  renderCurrentDetailSheet(spot, evaluation);
  recomputeAndRenderMap();
}

function openTimerSheet(): void {
  detailSheetEl.classList.add('hidden');
  detailSheetEl.setAttribute('aria-hidden', 'true');
  timerSheetEl.classList.remove('hidden');
  timerSheetEl.setAttribute('aria-hidden', 'false');
  backdropEl.classList.remove('hidden');
  timeDockEl.classList.add('dock-hidden');

  if (!state.activeTimer && !state.timerDraft) {
    const center = mapCtrl.getCenter();
    state.timerDraft = {
      label: 'Current Map Location',
      lat: center.lat,
      lon: center.lon,
    };
  }

  renderTimerSheet(timerContentEl, state.activeTimer, state.timerDraft, {
    onClose: closeAllSheets,
    onStart: (newTimer) => {
      state.activeTimer = newTimer;
      state.timerDraft = null;
      saveTimer(newTimer);
      syncTimerUi();
      openTimerSheet();
      showToast('Car pin saved & parking timer started');
    },
    onExtend: (extraMins) => {
      if (!state.activeTimer) return;
      const base = Math.max(Date.now(), state.activeTimer.expiresAt);
      state.activeTimer = {
        ...state.activeTimer,
        expiresAt: base + extraMins * 60_000,
      };
      saveTimer(state.activeTimer);
      syncTimerUi();
      openTimerSheet();
      showToast(`Extended parking timer by +${extraMins} min`);
    },
    onStop: () => {
      state.activeTimer = null;
      state.timerDraft = null;
      saveTimer(null);
      syncTimerUi();
      closeAllSheets();
      showToast('Parking session ended');
    },
    onLocateCar: () => {
      if (state.activeTimer) {
        state.autoSearchNextMove = true;
        mapCtrl.flyTo(state.activeTimer.lat, state.activeTimer.lon, 16.5);
      }
    },
    onNotify: (msg) => showToast(msg),
  });
}

function syncTimerUi(): void {
  const t = state.activeTimer;
  mapCtrl.setParkedCarPin(t, () => openTimerSheet());

  if (!t) {
    activeTimerPillEl.classList.add('hidden');
    timerFabDotEl.classList.add('hidden');
    return;
  }

  const remaining = t.expiresAt - Date.now();
  const expired = remaining <= 0;
  const urgent = !expired && remaining <= 15 * 60_000;

  activeTimerPillEl.classList.remove('hidden');
  activeTimerPillEl.classList.toggle('urgent', urgent || expired);
  activeTimerPillTextEl.textContent = expired ? 'EXPIRED' : formatCountdown(remaining);
  timerFabDotEl.classList.remove('hidden');

  if (!timerSheetEl.classList.contains('hidden')) {
    const digits = document.getElementById('timer-live-digits');
    const bar = document.getElementById('timer-progress-bar');
    if (digits) digits.textContent = expired ? '00:00' : formatCountdown(remaining);
    if (bar) {
      const total = Math.max(60_000, t.expiresAt - t.startedAt);
      const pct = Math.max(0, Math.min(100, (remaining / total) * 100));
      bar.style.width = `${pct.toFixed(1)}%`;
    }
  }
}

function matchesFilter(entry: EvaluatedSpotEntry, filter: FilterKey): boolean {
  if (filter === 'all') return true;
  if (filter === 'free') return entry.status === 'free';
  if (filter === 'paid') return entry.status === 'paid';
  if (filter === 'car-park') return entry.spot.category === 'car-park';
  if (filter === 'ev') return entry.spot.category === 'ev' || entry.status === 'ev';
  if (filter === 'disabled') return entry.spot.category === 'disabled' || entry.status === 'disabled';
  return true;
}

function inPaddedBox(spot: ParkingSpot, bbox: BBox | null, padFactor = 0.45): boolean {
  if (!bbox) return true;
  const latPad = (bbox.north - bbox.south) * padFactor;
  const lonPad = (bbox.east - bbox.west) * padFactor;
  return (
    spot.lat >= bbox.south - latPad &&
    spot.lat <= bbox.north + latPad &&
    spot.lon >= bbox.west - lonPad &&
    spot.lon <= bbox.east + lonPad
  );
}

function recomputeAndRenderMap(): void {
  const query = timeSlider.getQuery();
  const bbox = state.lastBBox;
  const merged = new Map<string, ParkingSpot>();
  const cpzMerged = new Map<string, CpzZone>();

  // Always include TfL & OSM spots in/near viewport
  for (const s of state.tflSpots) {
    if (inPaddedBox(s, bbox, 1.0)) merged.set(s.id, s);
  }
  for (const s of state.osmSpots) {
    if (inPaddedBox(s, bbox, 0.5)) merged.set(s.id, s);
  }

  // Include ONLY loaded borough chunks' spots within padded viewport so Time Slider stays 60fps across the UK!
  for (const chunk of getAllLoadedChunks()) {
    for (const s of chunk.spots) {
      if (inPaddedBox(s, bbox, 0.45)) {
        const override = state.spotOverrides[s.id];
        merged.set(s.id, override ? { ...s, ...override } : s);
      }
    }
    for (const s of chunk.suspensions ?? []) {
      const bayId = s.id.replace('camden-susp-', 'camden-');
      if (!merged.has(bayId) && inPaddedBox(s, bbox, 0.45)) merged.set(s.id, s);
    }
    for (const z of chunk.cpzZones ?? []) {
      cpzMerged.set(z.id, z);
    }
  }

  // Overlay loaded national DfT D-TRO tiles on top of council zone estimates
  for (const chunk of getAllLoadedDtroChunks()) {
    for (const s of chunk.spots) {
      if (inPaddedBox(s, bbox, 0.45)) {
        const override = state.spotOverrides[s.id];
        merged.set(s.id, override ? { ...s, ...override } : s);
      }
    }
    for (const z of chunk.cpzZones ?? []) {
      cpzMerged.set(z.id, z);
    }
  }

  // Merge any freshly-fetched live Camden bays & suspensions
  for (const s of state.camdenLiveSpots) {
    if (inPaddedBox(s, bbox, 0.45)) merged.set(s.id, s);
  }
  for (const s of state.camdenSuspensions) {
    const bayId = s.id.replace('camden-susp-', 'camden-');
    if (!merged.has(bayId) && inPaddedBox(s, bbox, 0.45)) merged.set(s.id, s);
  }

  // Keep currently selected spot in map so detail sheet never loses it
  if (state.selectedSpotId && state.allSpotsById.has(state.selectedSpotId) && !merged.has(state.selectedSpotId)) {
    merged.set(state.selectedSpotId, state.allSpotsById.get(state.selectedSpotId)!);
  }

  state.allSpotsById = merged;
  state.cpzZones = Array.from(cpzMerged.values());

  const visibleEntries: EvaluatedSpotEntry[] = [];
  let freeCount = 0;
  let paidCount = 0;
  let restrCount = 0;

  for (const spot of merged.values()) {
    const ev = evaluateSpot(spot, query, state.bankHolidays);
    state.lastEvalById.set(spot.id, ev);

    const entry: EvaluatedSpotEntry = { spot, status: ev.status, badge: ev.badge };
    if (!matchesFilter(entry, state.activeFilter)) continue;

    visibleEntries.push(entry);

    const inView =
      !bbox ||
      (spot.lat >= bbox.south && spot.lat <= bbox.north && spot.lon >= bbox.west && spot.lon <= bbox.east);
    if (inView) {
      if (ev.status === 'free') freeCount++;
      else if (ev.status === 'paid') paidCount++;
      else if (ev.status === 'restricted' || ev.status === 'suspended') restrCount++;
    }
  }

  mapCtrl.updateSpots(visibleEntries, state.selectedSpotId, state.selectedPoint);
  mapCtrl.updateCpzZones(state.cpzZones, query.start, state.cpzVisible);
  timeSlider.updateCounts(freeCount, paidCount, restrCount);

  if (state.selectedSpotId && !detailSheetEl.classList.contains('hidden')) {
    const spot = state.allSpotsById.get(state.selectedSpotId);
    const ev = state.lastEvalById.get(state.selectedSpotId);
    if (spot && ev) {
      renderCurrentDetailSheet(spot, ev);
    }
  }
}

/**
 * On-demand area search: triggered on startup, destination search, GPS locate,
 * or explicitly when the user taps the Google Maps-style "Search this area" button.
 */
async function searchCurrentArea(bbox: BBox, zoom: number): Promise<void> {
  state.lastBBox = bbox;
  state.lastZoom = zoom;
  state.lastSearchedCenter = {
    lat: (bbox.south + bbox.north) / 2,
    lon: (bbox.west + bbox.east) / 2,
  };
  hideSearchAreaPrompt();

  if (viewportAbort) viewportAbort.abort();
  viewportAbort = new AbortController();
  const signal = viewportAbort.signal;

  if (zoom < 12.2) {
    setUncoveredNotice(false);
    setStatus('Zoom in slightly to load street-by-street parking', false);
    recomputeAndRenderMap();
    return;
  }

  setStatus('Searching this area…', true);

  const { matching, loadedNow, dtroMatching, dtroLoadedNow, tooWide } = await loadAreasForBBox(bbox);
  if (signal.aborted) return;

  if (tooWide) {
    setUncoveredNotice(false);
    setStatus('Zoom in closer to search street-by-street', false);
    recomputeAndRenderMap();
    return;
  }

  // Also fetch live Camden bays when searching inside Camden, and OSM car parks/EV when outside covered boroughs (or zoomed in)
  const extraTasks: Promise<void>[] = [];

  if (intersectsCamden(bbox) && zoom >= 13.8) {
    extraTasks.push(
      fetchCamdenBays(bbox, signal)
        .then((bays) => {
          if (!signal.aborted && bays.length > 0) {
            const m = new Map(state.camdenLiveSpots.map((b) => [b.id, b]));
            for (const b of bays) m.set(b.id, b);
            state.camdenLiveSpots = Array.from(m.values());
          }
        })
        .catch(() => undefined)
    );
  }

  // Render borough chunks immediately before waiting on any extra live API call
  recomputeAndRenderMap();

  const countInViewBySource = () => {
    const counts = new Map<string, number>();
    let total = 0;
    let filtered = 0;
    for (const s of state.allSpotsById.values()) {
      if (s.lat >= bbox.south && s.lat <= bbox.north && s.lon >= bbox.west && s.lon <= bbox.east) {
        total++;
        counts.set(s.source, (counts.get(s.source) ?? 0) + 1);
        const ev = state.lastEvalById.get(s.id);
        if (ev && matchesFilter({ spot: s, status: ev.status, badge: ev.badge }, state.activeFilter)) {
          filtered++;
        }
      }
    }
    return { total, filtered, counts };
  };

  let viewStats = countInViewBySource();

  // Only hit public Overpass when current viewport has sparse coverage (< 10 spots)
  if (viewStats.total < 10 && zoom >= 13.0) {
    extraTasks.push(
      fetchOsmParking(bbox, signal)
        .then((osm) => {
          if (!signal.aborted && osm.length > 0) state.osmSpots = osm;
        })
        .catch(() => undefined)
    );
  }

  if (extraTasks.length > 0) {
    await Promise.all(extraTasks);
    if (signal.aborted) return;
    recomputeAndRenderMap();
    viewStats = countInViewBySource();
  }

  // Only show council names that actually contributed >= 1 street/spot inside the current viewport (deduped across sub-tiles)
  const areaNameById = new Map<string, string>();
  for (const a of state.areasIndex) {
    areaNameById.set(a.id, a.name);
    const baseId = a.id.replace(/-\d+$/, '');
    if (!areaNameById.has(baseId)) areaNameById.set(baseId, a.name);
  }
  const contributingBoroughs = Array.from(
    new Set(
      Array.from(viewStats.counts.entries())
        .filter(([src]) => src !== 'osm' && src !== 'tfl')
        .sort((a, b) => b[1] - a[1])
        .map(([src]) =>
          src === 'dft-dtro'
            ? 'DfT D-TRO'
            : areaNameById.get(src) || src.replace(/-/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
        )
    )
  );

  const isUncovered = matching.length === 0 && dtroMatching.length === 0 && contributingBoroughs.length === 0;
  setUncoveredNotice(isUncovered);

  if (state.activeFilter !== 'all' && viewStats.filtered === 0 && viewStats.total > 0) {
    const label = contributingBoroughs.length > 0 ? contributingBoroughs.slice(0, 2).join(' & ') : 'This area';
    const filterName = state.activeFilter === 'free' ? 'Free' : state.activeFilter === 'paid' ? 'Paid' : state.activeFilter;
    setStatus(`${label} · 0 ${filterName} now (${viewStats.total} spots — tap All or slide time)`, false);
  } else if (contributingBoroughs.length > 0) {
    const names = contributingBoroughs.slice(0, 2).join(' & ');
    setStatus(`${names} · ${viewStats.filtered} streets/spots in view`, false);
  } else if ((loadedNow.length > 0 || dtroLoadedNow.length > 0) && viewStats.total === 0) {
    setStatus('No street data inside this view · pan slightly or zoom out', false);
  } else if (state.osmSpots.length > 0 && viewStats.total > 0) {
    setStatus(`Car parks & EV only · ${viewStats.filtered} in view`, false);
  } else {
    setStatus('No street CPZ pack here yet · zoom in for car parks', false);
  }
}

// Initialize controllers
const timeSlider = new TimeSliderController(() => {
  recomputeAndRenderMap();
});

const mapCtrl = new MapController(document.getElementById('map')!, {
  onSpotClick: (spotId, clicked) => openDetailSheet(spotId, clicked),
  onMoveEnd: (bbox, zoom) => {
    state.lastBBox = bbox;
    state.lastZoom = zoom;

    if (state.autoSearchNextMove) {
      state.autoSearchNextMove = false;
      void searchCurrentArea(bbox, zoom);
      return;
    }

    // Re-evaluate already-loaded data for the new viewport at 60fps with ZERO network calls
    recomputeAndRenderMap();

    // Show Google Maps-style "Search this area" button if user panned away or entered an unloaded borough
    const centerLat = (bbox.south + bbox.north) / 2;
    const centerLon = (bbox.west + bbox.east) / 2;
    const movedFar =
      !state.lastSearchedCenter ||
      Math.hypot(centerLat - state.lastSearchedCenter.lat, centerLon - state.lastSearchedCenter.lon) > 0.004;
    const hasUnloadedBorough =
      findIntersectingAreas(state.areasIndex, bbox).some((a) => !isAreaLoaded(a.id)) ||
      findIntersectingDtroAreas(state.dtroIndex, bbox).some((a) => !isDtroAreaLoaded(a.id));

    if ((movedFar || hasUnloadedBorough) && zoom >= 12.2) {
      showSearchAreaPrompt(bbox);
    }
  },
});

// Start centered on Richmond Town / Kew
mapCtrl.map.jumpTo({ center: [-0.2995, 51.4635], zoom: 14.8 });

// Wire "Search this area" pill button
searchAreaBtnEl.addEventListener('click', () => {
  const b = mapCtrl.map.getBounds();
  void searchCurrentArea(
    { south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() },
    mapCtrl.map.getZoom()
  );
});

// Wire Filters & CPZ Toggle
document.querySelectorAll<HTMLButtonElement>('.chip[data-filter]').forEach((chip) => {
  chip.addEventListener('click', () => {
    state.activeFilter = (chip.dataset.filter as FilterKey) || 'all';
    document.querySelectorAll<HTMLButtonElement>('.chip[data-filter]').forEach((c) => {
      c.classList.toggle('active', c === chip);
    });
    recomputeAndRenderMap();
  });
});

const cpzToggleBtn = document.getElementById('cpz-toggle') as HTMLButtonElement;
cpzToggleBtn.addEventListener('click', () => {
  state.cpzVisible = !state.cpzVisible;
  cpzToggleBtn.classList.toggle('active', state.cpzVisible);
  cpzToggleBtn.setAttribute('aria-pressed', String(state.cpzVisible));
  if (state.cpzVisible) {
    if (state.cpzZones.length > 0) {
      setStatus(`Showing ${state.cpzZones.length} CPZ zone overlays`, false);
    } else {
      showToast('CPZ polygon overlays are available in Camden, H&F, RBKC, Kingston, Merton, Lambeth & more');
    }
  }
  recomputeAndRenderMap();
});

// Wire Top Buttons & Backdrop
backdropEl.addEventListener('click', closeAllSheets);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeAllSheets();
});

document.getElementById('timer-open-btn')?.addEventListener('click', () => {
  state.timerDraft = null;
  openTimerSheet();
});
activeTimerPillEl.addEventListener('click', () => openTimerSheet());

document.getElementById('locate-btn')?.addEventListener('click', () => {
  if (!navigator.geolocation) {
    showToast('GPS location is not supported in this browser');
    return;
  }
  setStatus('Finding your GPS location…', true);
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      const { latitude, longitude } = pos.coords;
      mapCtrl.setUserLocation(latitude, longitude);
      state.autoSearchNextMove = true;
      mapCtrl.flyTo(latitude, longitude, 15.6);
    },
    () => {
      setStatus('Location permission denied', false);
      showToast('Enable location access to centre on your position');
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
});

// Wire Google Maps-Style Search Box (Photon POI + Postcodes.io + Quick Places)
const searchInput = document.getElementById('search-input') as HTMLInputElement;
const searchClear = document.getElementById('search-clear') as HTMLButtonElement;
const searchResultsEl = document.getElementById('search-results')!;
let searchDebounce: number | null = null;

function selectSearchItem(pick: SearchResult): void {
  searchInput.value = pick.label;
  searchClear.classList.remove('hidden');
  searchResultsEl.classList.add('hidden');
  searchInput.blur();
  state.destination = { lat: pick.lat, lon: pick.lon, label: pick.label };
  mapCtrl.setDestinationPin(state.destination);
  state.autoSearchNextMove = true;
  mapCtrl.flyTo(pick.lat, pick.lon, pick.zoom ?? 15.4);
}

function renderSearchDropdown(items: SearchResult[]): void {
  currentSearchItems = items;
  if (items.length === 0) {
    searchResultsEl.classList.add('hidden');
    return;
  }
  searchResultsEl.innerHTML = items
    .map(
      (item, idx) => `
      <button class="search-item" data-idx="${idx}" type="button" role="option">
        <span class="search-item-title">${item.label}</span>
        <span class="search-item-sub">${item.sublabel}</span>
      </button>`
    )
    .join('');

  searchResultsEl.querySelectorAll<HTMLButtonElement>('.search-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      const pick = items[parseInt(btn.dataset.idx || '0', 10)];
      if (pick) selectSearchItem(pick);
    });
  });

  searchResultsEl.classList.remove('hidden');
}

searchInput.addEventListener('focus', () => {
  if (!searchInput.value.trim()) {
    renderSearchDropdown(QUICK_PLACES);
  } else if (currentSearchItems.length > 0) {
    searchResultsEl.classList.remove('hidden');
  }
});

searchInput.addEventListener('input', () => {
  const q = searchInput.value.trim();
  searchClear.classList.toggle('hidden', q.length === 0);
  if (searchDebounce) window.clearTimeout(searchDebounce);
  searchDebounce = window.setTimeout(async () => {
    const items = await searchUkLocation(q, mapCtrl.getCenter());
    renderSearchDropdown(items);
  }, 200);
});

searchInput.addEventListener('keydown', async (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    const q = searchInput.value.trim();
    if (!q) return;
    const items = await searchUkLocation(q, mapCtrl.getCenter());
    if (items[0]) selectSearchItem(items[0]);
  }
});

searchClear.addEventListener('click', () => {
  searchInput.value = '';
  searchClear.classList.add('hidden');
  searchResultsEl.classList.add('hidden');
  state.destination = null;
  mapCtrl.setDestinationPin(null);
  searchInput.focus();
});

document.addEventListener('click', (e) => {
  const target = e.target as Node;
  if (!document.getElementById('search-box')?.contains(target) && !searchResultsEl.contains(target)) {
    searchResultsEl.classList.add('hidden');
  }
});

interface CoreLondonData {
  bankHolidays?: [string, string][];
  tflCarParks?: ParkingSpot[];
}

async function bootstrap(): Promise<void> {
  syncTimerUi();
  window.setInterval(syncTimerUi, 1000);

  // Load ONLY tiny indices + verified overrides + core London metadata on startup!
  const [areas, dtroAreas, overrides, core] = await Promise.all([
    loadAreasIndex(),
    loadDtroIndex(),
    loadStreetOverrides(),
    fetch('./data/core-london.json')
      .then((r) => (r.ok ? (r.json() as Promise<CoreLondonData>) : null))
      .catch(() => null),
  ]);

  state.areasIndex = areas;
  state.dtroIndex = dtroAreas;
  state.spotOverrides = overrides;
  if (core?.bankHolidays?.length) {
    state.bankHolidays = new Map(core.bankHolidays);
    timeSlider.setBankHolidays(state.bankHolidays);
  }
  if (core?.tflCarParks?.length) {
    state.tflSpots = core.tflCarParks;
  }

  // Trigger initial area search once index is ready
  const b = mapCtrl.map.getBounds();
  await searchCurrentArea(
    { south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() },
    mapCtrl.map.getZoom()
  );

  // Refresh live Bank Holidays, TfL Car Parks, and Camden suspensions quietly in background
  const [holidays, tfl, suspensions] = await Promise.all([
    loadUkBankHolidays(),
    loadTflCarParks(),
    loadCamdenSuspensions(),
  ]);
  if (holidays.size > 0) {
    state.bankHolidays = holidays;
    timeSlider.setBankHolidays(holidays);
  }
  if (tfl.length > 0) state.tflSpots = tfl;
  if (suspensions.spots.length > 0) state.camdenSuspensions = suspensions.spots;
  recomputeAndRenderMap();

  if ('serviceWorker' in navigator && import.meta.env.PROD) {
    navigator.serviceWorker.register('./sw.js').catch(() => undefined);
  }
}

void bootstrap();
