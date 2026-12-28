import type { ActiveTimer } from '../types';
import { formatUkTime } from '../rules/timeParser';

const STORAGE_KEY = 'uk-parking:active-timer:v1';

export interface TimerDraft {
  spotId?: string;
  label: string;
  lat: number;
  lon: number;
  suggestedEndAt?: Date;
  cashlessCode?: string;
}

export function loadSavedTimer(): ActiveTimer | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as ActiveTimer;
    if (!parsed || typeof parsed.expiresAt !== 'number') return null;
    return parsed;
  } catch {
    return null;
  }
}

export function saveTimer(timer: ActiveTimer | null): void {
  try {
    if (!timer) localStorage.removeItem(STORAGE_KEY);
    else localStorage.setItem(STORAGE_KEY, JSON.stringify(timer));
  } catch {
    // Ignore quota errors
  }
}

export function formatCountdown(remainingMs: number): string {
  const clamped = Math.max(0, Math.floor(remainingMs / 1000));
  const hrs = Math.floor(clamped / 3600);
  const mins = Math.floor((clamped % 3600) / 60);
  const secs = clamped % 60;
  if (hrs > 0) {
    return `${String(hrs).padStart(2, '0')}:${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function toIcsUtc(date: Date): string {
  return date.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}Z$/, 'Z');
}

/**
 * Generates a native .ics calendar alert (works on iOS Safari & Android) with a 15-minute prior alarm
 * so drivers get a reliable lock-screen notification even if the browser PWA is backgrounded.
 */
export function downloadParkingIcs(timer: ActiveTimer): void {
  const end = new Date(timer.expiresAt);
  const start = new Date(Math.max(Date.now(), timer.expiresAt - 15 * 60_000));
  const desc = [
    `Parking expires at ${formatUkTime(end)} (UK time).`,
    timer.note ? `Note: ${timer.note}` : '',
    timer.cashlessCode ? `Pay code: ${timer.cashlessCode}` : '',
    `Map: https://www.google.com/maps/search/?api=1&query=${timer.lat},${timer.lon}`,
  ]
    .filter(Boolean)
    .join('\\n');

  const ics = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//UK Parking PWA//EN',
    'BEGIN:VEVENT',
    `UID:${timer.id}@uk-parking`,
    `DTSTAMP:${toIcsUtc(new Date())}`,
    `DTSTART:${toIcsUtc(start)}`,
    `DTEND:${toIcsUtc(end)}`,
    `SUMMARY:Move Car — ${timer.label.replace(/[,;\n]/g, ' ')}`,
    `DESCRIPTION:${desc}`,
    'BEGIN:VALARM',
    'TRIGGER:-PT0M',
    'ACTION:DISPLAY',
    'DESCRIPTION:Parking expires in 15 minutes!',
    'END:VALARM',
    'END:VEVENT',
    'END:VCALENDAR',
  ].join('\r\n');

  const blob = new Blob([ics], { type: 'text/calendar;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `parking-reminder-${formatUkTime(end).replace(':', '')}.ics`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

export function renderTimerSheet(
  container: HTMLElement,
  timer: ActiveTimer | null,
  draft: TimerDraft | null,
  callbacks: {
    onClose: () => void;
    onStart: (newTimer: ActiveTimer) => void;
    onExtend: (extraMins: number) => void;
    onStop: () => void;
    onLocateCar: () => void;
    onNotify: (msg: string) => void;
  }
): void {
  if (!timer) {
    const label = draft?.label || 'Current Map Location';
    const lat = draft?.lat ?? 51.5245;
    const lon = draft?.lon ?? -0.1378;
    const suggested = draft?.suggestedEndAt;
    const suggestedValid = suggested && suggested.getTime() > Date.now() + 10 * 60_000;

    container.innerHTML = `
      <div class="sheet-top">
        <div>
          <span class="status-tag tag-teal">Parking Timer &amp; Car Pin</span>
          <h2 class="sheet-title">${escapeHtml(label)}</h2>
        </div>
        <button class="sheet-close" id="timer-close-btn" type="button" aria-label="Close">✕</button>
      </div>

      <p class="sheet-subtitle">Save your parked car location and start a countdown that stays accurate even if your phone locks.</p>

      ${
        suggestedValid && suggested
          ? `<button id="timer-until-restriction" class="preset-highlight-btn" type="button">
              <span>⏱ Until restriction starts (${formatUkTime(suggested)})</span>
              <strong>Auto-set</strong>
            </button>`
          : ''
      }

      <div class="timer-presets" role="group" aria-label="Select parking duration">
        <button class="preset-btn" data-mins="30" type="button">30 min</button>
        <button class="preset-btn" data-mins="60" type="button">1 hour</button>
        <button class="preset-btn active" data-mins="120" type="button">2 hours</button>
        <button class="preset-btn" data-mins="180" type="button">3 hours</button>
        <button class="preset-btn" data-mins="240" type="button">4 hours</button>
        <button class="preset-btn" data-mins="480" type="button">8 hours</button>
      </div>

      <label class="field-label" for="timer-note-input">Optional note (street landmark, bay or floor)</label>
      <input
        id="timer-note-input"
        class="text-input"
        type="text"
        maxlength="90"
        placeholder="e.g. Opposite café, bay near junction…"
        value="${draft?.cashlessCode ? `Pay code: ${escapeHtml(draft.cashlessCode)}` : ''}"
      />

      <div class="sheet-actions">
        <button id="timer-start-btn" class="btn-primary" type="button">
          Save Car Pin &amp; Start Timer
        </button>
      </div>
    `;

    let selectedMins = 120;
    let explicitEndMs: number | null = null;

    container.querySelector('#timer-close-btn')?.addEventListener('click', callbacks.onClose);

    const presetBtns = container.querySelectorAll<HTMLButtonElement>('.preset-btn');
    presetBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        explicitEndMs = null;
        selectedMins = parseInt(btn.dataset.mins || '120', 10);
        presetBtns.forEach((b) => b.classList.toggle('active', b === btn));
      });
    });

    container.querySelector('#timer-until-restriction')?.addEventListener('click', () => {
      if (!suggested) return;
      explicitEndMs = suggested.getTime();
      const note = (container.querySelector('#timer-note-input') as HTMLInputElement)?.value.trim() || '';
      callbacks.onStart({
        id: `t-${Date.now()}`,
        spotId: draft?.spotId,
        label,
        lat,
        lon,
        startedAt: Date.now(),
        expiresAt: explicitEndMs,
        note,
        cashlessCode: draft?.cashlessCode,
      });
    });

    container.querySelector('#timer-start-btn')?.addEventListener('click', () => {
      const note = (container.querySelector('#timer-note-input') as HTMLInputElement)?.value.trim() || '';
      const now = Date.now();
      callbacks.onStart({
        id: `t-${now}`,
        spotId: draft?.spotId,
        label,
        lat,
        lon,
        startedAt: now,
        expiresAt: explicitEndMs ?? now + selectedMins * 60_000,
        note,
        cashlessCode: draft?.cashlessCode,
      });
    });

    return;
  }

  // Active Timer View
  const remaining = timer.expiresAt - Date.now();
  const isExpired = remaining <= 0;
  const isUrgent = !isExpired && remaining <= 15 * 60_000;
  const total = Math.max(60_000, timer.expiresAt - timer.startedAt);
  const pct = Math.max(0, Math.min(100, (remaining / total) * 100));
  const walkUrl = `https://www.google.com/maps/dir/?api=1&destination=${timer.lat},${timer.lon}&travelmode=walking`;

  container.innerHTML = `
    <div class="sheet-top">
      <div>
        <span class="status-tag ${isExpired ? 'tag-restricted' : isUrgent ? 'tag-paid' : 'tag-free'}">
          ${isExpired ? 'Session Expired' : isUrgent ? 'Expiring Soon' : 'Parked · Active Timer'}
        </span>
        <h2 class="sheet-title">${escapeHtml(timer.label)}</h2>
      </div>
      <button class="sheet-close" id="timer-close-btn" type="button" aria-label="Close">✕</button>
    </div>

    <div class="countdown-card ${isExpired ? 'expired' : isUrgent ? 'urgent' : ''}">
      <div class="countdown-digits" id="timer-live-digits">${isExpired ? '00:00' : formatCountdown(remaining)}</div>
      <div class="countdown-meta">
        <span>Expires at <strong>${formatUkTime(new Date(timer.expiresAt))}</strong> UK</span>
        ${timer.note ? `<span>· ${escapeHtml(timer.note)}</span>` : ''}
      </div>
      <div class="progress-track">
        <div class="progress-bar" id="timer-progress-bar" style="width:${pct.toFixed(1)}%"></div>
      </div>
    </div>

    <div class="extend-row">
      <button class="extend-btn" data-add="15" type="button">+15 min</button>
      <button class="extend-btn" data-add="30" type="button">+30 min</button>
      <button class="extend-btn" data-add="60" type="button">+1 hour</button>
      <button id="timer-ics-btn" class="extend-btn extend-ics" type="button">📅 Phone Alert (.ics)</button>
    </div>

    <div class="sheet-actions two-col">
      <a class="btn-secondary" href="${walkUrl}" target="_blank" rel="noopener noreferrer">Walk to Car</a>
      <button id="timer-locate-btn" class="btn-secondary" type="button">Show Car Pin</button>
    </div>

    <button id="timer-stop-btn" class="btn-danger-ghost" type="button">End Parking Session</button>
  `;

  container.querySelector('#timer-close-btn')?.addEventListener('click', callbacks.onClose);
  container.querySelector('#timer-locate-btn')?.addEventListener('click', () => {
    callbacks.onLocateCar();
    callbacks.onClose();
  });
  container.querySelector('#timer-stop-btn')?.addEventListener('click', callbacks.onStop);
  container.querySelector('#timer-ics-btn')?.addEventListener('click', () => {
    downloadParkingIcs(timer);
    callbacks.onNotify('Calendar alert (.ics) downloaded — open to add a 15m lock-screen reminder');
  });

  container.querySelectorAll<HTMLButtonElement>('.extend-btn[data-add]').forEach((btn) => {
    btn.addEventListener('click', () => {
      callbacks.onExtend(parseInt(btn.dataset.add || '15', 10));
    });
  });
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
