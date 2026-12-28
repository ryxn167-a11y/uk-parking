import './styles.css';
import type { ActiveTimer, BBox, CpzZone, EvaluationResult, FilterKey, ParkingSpot } from './types';
import { loadUkBankHolidays } from './data/bankHolidays';
import { fetchCamdenBays, intersectsCamden, loadCamdenCpzs, loadCamdenSuspensions } from './data/camden';
import { loadTflCarParks } from './data/tfl';
import { fetchOsmParking } from './data/osm';
import { QUICK_PLACES, searchUkLocation } from './data/search';
import { evaluateSpot } from './rules/timeParser';
import { MapController } from './ui/mapController';
import type { EvaluatedSpotEntry } from './ui/mapController';
import { TimeSliderController } from './ui/timeSlider';
import { renderDetailSheet } from './ui/sheet';
import { formatCountdown, loadSavedTimer, renderTimerSheet, saveTimer } from './ui/timer';
import type { TimerDraft } from './ui/timer';

const state = {
  bankHolidays: new Map<string, string>(),
  cpzZones: [] as CpzZone[],
  cpzVisible: false,
  tflSpots: [] as ParkingSpot[],
  camdenSpots: [] as ParkingSpot[],
  camdenSuspensions: [] as ParkingSpot[],
  osmSpots: [] as ParkingSpot[],
  allSpotsById: new Map<string, ParkingSpot>(),
  lastEvalById: new Map<string, EvaluationResult>(),
  activeFilter: 'all' as FilterKey,
  selectedSpotId: null as string | null,
  activeTimer: loadSavedTimer() as ActiveTimer | null,
  timerDraft: null as TimerDraft | null,
  lastBBox: null as BBox | null,
  lastZoom: 16.1,
};

const statusTextEl = document.getElementById('status-text')!;
const statusSpinnerEl = document.getElementById('status-spinner')!;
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
let viewportDebounce: number | null = null;
let toastTimer: number | null = null;

function showToast(message: string): void {
  toastEl.textContent = message;
  toastEl.classList.remove('hidden');
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toastEl.classList.add('hidden'), 3000);
}

function setStatus(text: string, loading = false): void {
  statusTextEl.textContent = text;
  statusSpinnerEl.classList.toggle('hidden', !loading);
}

function closeAllSheets(): void {
  state.selectedSpotId = null;
  detailSheetEl.classList.add('hidden');
  detailSheetEl.setAttribute('aria-hidden', 'true');
  timerSheetEl.classList.add('hidden');
  timerSheetEl.setAttribute('aria-hidden', 'true');
  backdropEl.classList.add('hidden');
  timeDockEl.classList.remove('dock-hidden');
  recomputeAndRenderMap();
}

function openDetailSheet(spotId: string): void {
  const spot = state.allSpotsById.get(spotId);
  if (!spot) return;

  state.selectedSpotId = spotId;
  const evaluation = evaluateSpot(spot, timeSlider.getQuery(), state.bankHolidays);
  state.lastEvalById.set(spotId, evaluation);

  timerSheetEl.classList.add('hidden');
  timerSheetEl.setAttribute('aria-hidden', 'true');
  detailSheetEl.classList.remove('hidden');
  detailSheetEl.setAttribute('aria-hidden', 'false');
  backdropEl.classList.remove('hidden');
  timeDockEl.classList.add('dock-hidden');

  renderDetailSheet(detailContentEl, spot, evaluation, {
    onClose: closeAllSheets,
    onParkHere: (selectedSpot, ev) => {
      state.timerDraft = {
        spotId: selectedSpot.id,
        label: selectedSpot.name,
        lat: selectedSpot.lat,
        lon: selectedSpot.lon,
        suggestedEndAt: ev.freeUntil,
        cashlessCode: selectedSpot.cashlessCode,
      };
      openTimerSheet();
    },
    onCopyCode: (code) => {
      navigator.clipboard?.writeText(code).catch(() => undefined);
      showToast(`Copied pay-by-phone code: ${code}`);
    },
  });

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
        mapCtrl.flyTo(state.activeTimer.lat, state.activeTimer.lon, 17);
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

  // Keep live digits updated if timer sheet is currently visible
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

function recomputeAndRenderMap(): void {
  const query = timeSlider.getQuery();
  const merged = new Map<string, ParkingSpot>();

  for (const s of state.tflSpots) merged.set(s.id, s);
  for (const s of state.osmSpots) merged.set(s.id, s);
  for (const s of state.camdenSpots) merged.set(s.id, s);
  for (const s of state.camdenSuspensions) {
    // Only add standalone suspension marker if not already covered by a bay in view
    const bayId = s.id.replace('camden-susp-', 'camden-');
    if (!merged.has(bayId)) merged.set(s.id, s);
  }

  state.allSpotsById = merged;

  const visibleEntries: EvaluatedSpotEntry[] = [];
  let freeCount = 0;
  let paidCount = 0;
  let restrCount = 0;
  const bbox = state.lastBBox;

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

  mapCtrl.updateSpots(visibleEntries, state.selectedSpotId);
  mapCtrl.updateCpzZones(state.cpzZones, query.start, state.cpzVisible);
  timeSlider.updateCounts(freeCount, paidCount, restrCount);

  // If detail sheet is open while scrubbing the slider, refresh its verdict live
  if (state.selectedSpotId && !detailSheetEl.classList.contains('hidden')) {
    const spot = state.allSpotsById.get(state.selectedSpotId);
    const ev = state.lastEvalById.get(state.selectedSpotId);
    if (spot && ev) {
      renderDetailSheet(detailContentEl, spot, ev, {
        onClose: closeAllSheets,
        onParkHere: (selectedSpot, evaluation) => {
          state.timerDraft = {
            spotId: selectedSpot.id,
            label: selectedSpot.name,
            lat: selectedSpot.lat,
            lon: selectedSpot.lon,
            suggestedEndAt: evaluation.freeUntil,
            cashlessCode: selectedSpot.cashlessCode,
          };
          openTimerSheet();
        },
        onCopyCode: (code) => {
          navigator.clipboard?.writeText(code).catch(() => undefined);
          showToast(`Copied pay-by-phone code: ${code}`);
        },
      });
    }
  }
}

async function refreshViewportData(bbox: BBox, zoom: number): Promise<void> {
  state.lastBBox = bbox;
  state.lastZoom = zoom;

  if (viewportAbort) viewportAbort.abort();
  viewportAbort = new AbortController();
  const signal = viewportAbort.signal;

  const inCamden = intersectsCamden(bbox);
  const needCamden = inCamden && zoom >= 13.4;
  const needOsm = zoom >= 12.8;

  if (!needCamden && !needOsm) {
    setStatus(`Zoom in to load street bays & car parks (${state.tflSpots.length} TfL loaded)`, false);
    recomputeAndRenderMap();
    return;
  }

  setStatus(needCamden ? 'Loading Camden HD bays & car parks…' : 'Loading UK OpenStreetMap car parks…', true);

  const tasks: Promise<void>[] = [];

  if (needCamden) {
    tasks.push(
      fetchCamdenBays(bbox, signal)
        .then((bays) => {
          if (!signal.aborted && bays.length > 0) {
            const merged = new Map(state.camdenSpots.map((b) => [b.id, b]));
            for (const b of bays) merged.set(b.id, b);
            state.camdenSpots = Array.from(merged.values());
          }
        })
        .catch(() => undefined)
    );
  }

  if (needOsm) {
    tasks.push(
      fetchOsmParking(bbox, signal)
        .then((osm) => {
          if (!signal.aborted && osm.length > 0) state.osmSpots = osm;
        })
        .catch(() => undefined)
    );
  }

  await Promise.all(tasks);
  if (signal.aborted) return;

  recomputeAndRenderMap();

  if (needCamden && state.camdenSpots.length > 0) {
    const inViewCamden = state.camdenSpots.filter(
      (s) => s.lat >= bbox.south && s.lat <= bbox.north && s.lon >= bbox.west && s.lon <= bbox.east
    ).length;
    setStatus(
      `Camden HD · ${inViewCamden} bays in view${state.osmSpots.length > 0 ? ` + ${state.osmSpots.length} OSM` : ''}`,
      false
    );
  } else if (state.osmSpots.length > 0) {
    setStatus(`UK-wide OSM · ${state.osmSpots.length} car parks & EV`, false);
  } else {
    setStatus('Pan or zoom in to inspect parking', false);
  }
}

// Initialize controllers
const timeSlider = new TimeSliderController(() => {
  recomputeAndRenderMap();
});

const mapCtrl = new MapController(document.getElementById('map')!, {
  onSpotClick: (spotId) => openDetailSheet(spotId),
  onMoveEnd: (bbox, zoom) => {
    if (viewportDebounce) window.clearTimeout(viewportDebounce);
    viewportDebounce = window.setTimeout(() => {
      void refreshViewportData(bbox, zoom);
    }, 260);
  },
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
cpzToggleBtn.addEventListener('click', async () => {
  state.cpzVisible = !state.cpzVisible;
  cpzToggleBtn.classList.toggle('active', state.cpzVisible);
  cpzToggleBtn.setAttribute('aria-pressed', String(state.cpzVisible));
  if (state.cpzVisible && state.cpzZones.length === 0) {
    setStatus('Loading Camden CPZ zones…', true);
    state.cpzZones = await loadCamdenCpzs();
  }
  if (state.cpzVisible) {
    setStatus(`Showing ${state.cpzZones.length} Camden CPZ zones`, false);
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
      mapCtrl.flyTo(latitude, longitude, 16.3);
      setStatus('Centred on your location', false);
    },
    () => {
      setStatus('Location permission denied', false);
      showToast('Enable location access to centre on your position');
    },
    { enableHighAccuracy: true, timeout: 8000 }
  );
});

// Wire Search Box (Postcodes.io + Quick Places)
const searchInput = document.getElementById('search-input') as HTMLInputElement;
const searchClear = document.getElementById('search-clear') as HTMLButtonElement;
const searchResultsEl = document.getElementById('search-results')!;
let searchDebounce: number | null = null;

function renderSearchDropdown(items: typeof QUICK_PLACES): void {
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
      if (!pick) return;
      searchInput.value = pick.label;
      searchClear.classList.remove('hidden');
      searchResultsEl.classList.add('hidden');
      searchInput.blur();
      mapCtrl.flyTo(pick.lat, pick.lon, pick.zoom ?? 15.8);
    });
  });

  searchResultsEl.classList.remove('hidden');
}

searchInput.addEventListener('focus', () => {
  if (!searchInput.value.trim()) {
    renderSearchDropdown(QUICK_PLACES);
  }
});

searchInput.addEventListener('input', () => {
  const q = searchInput.value.trim();
  searchClear.classList.toggle('hidden', q.length === 0);
  if (searchDebounce) window.clearTimeout(searchDebounce);
  searchDebounce = window.setTimeout(async () => {
    const items = await searchUkLocation(q);
    renderSearchDropdown(items);
  }, 220);
});

searchClear.addEventListener('click', () => {
  searchInput.value = '';
  searchClear.classList.add('hidden');
  searchResultsEl.classList.add('hidden');
  searchInput.focus();
});

document.addEventListener('click', (e) => {
  const target = e.target as Node;
  if (!document.getElementById('search-box')?.contains(target) && !searchResultsEl.contains(target)) {
    searchResultsEl.classList.add('hidden');
  }
});

interface LondonSnapshot {
  bankHolidays?: [string, string][];
  camdenBays?: ParkingSpot[];
  cpzZones?: CpzZone[];
  suspensions?: ParkingSpot[];
  tflCarParks?: ParkingSpot[];
}

async function hydrateFromSnapshot(): Promise<void> {
  try {
    const res = await fetch('./data/london-snapshot.json');
    if (!res.ok) return;
    const snap = (await res.json()) as LondonSnapshot;
    if (snap.bankHolidays?.length) {
      state.bankHolidays = new Map(snap.bankHolidays);
      timeSlider.setBankHolidays(state.bankHolidays);
    }
    if (snap.camdenBays?.length) {
      const merged = new Map(snap.camdenBays.map((b) => [b.id, b]));
      for (const existing of state.camdenSpots) merged.set(existing.id, existing);
      state.camdenSpots = Array.from(merged.values());
    }
    if (snap.cpzZones?.length && state.cpzZones.length === 0) {
      state.cpzZones = snap.cpzZones;
    }
    if (snap.suspensions?.length && state.camdenSuspensions.length === 0) {
      state.camdenSuspensions = snap.suspensions;
    }
    if (snap.tflCarParks?.length && state.tflSpots.length === 0) {
      state.tflSpots = snap.tflCarParks;
    }
    recomputeAndRenderMap();
    setStatus(`Camden HD · ${state.camdenSpots.length} bays ready`, false);
  } catch {
    // Non-fatal: live APIs will populate instead
  }
}

// Bootstrap static snapshot immediately, then sync fresh live feeds in background
async function bootstrap(): Promise<void> {
  syncTimerUi();
  window.setInterval(syncTimerUi, 1000);

  await hydrateFromSnapshot();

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
