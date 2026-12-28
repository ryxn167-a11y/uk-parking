import type { TimeQuery } from '../types';
import { getUkLocalParts } from '../rules/timeParser';

export class TimeSliderController {
  private dayOffset = 0; // 0..6
  private slotIndex = 48; // 0..95 (15-min steps in UK day)
  private durationMins = 120;
  private isLiveNow = true;
  private bankHolidays = new Map<string, string>();
  private onChange: (query: TimeQuery) => void;

  private dayPillsEl: HTMLElement;
  private rangeEl: HTMLInputElement;
  private rangeValEl: HTMLElement;
  private datetimeLabelEl: HTMLElement;
  private bhBadgeEl: HTMLElement;
  private dockBodyEl: HTMLElement;
  private collapseBtnEl: HTMLButtonElement;

  constructor(onChange: (query: TimeQuery) => void) {
    this.onChange = onChange;
    this.dayPillsEl = document.getElementById('day-pills')!;
    this.rangeEl = document.getElementById('time-range') as HTMLInputElement;
    this.rangeValEl = document.getElementById('time-range-value')!;
    this.datetimeLabelEl = document.getElementById('dock-datetime-label')!;
    this.bhBadgeEl = document.getElementById('dock-bh-badge')!;
    this.dockBodyEl = document.getElementById('dock-body')!;
    this.collapseBtnEl = document.getElementById('dock-collapse-btn') as HTMLButtonElement;

    this.syncToNow(false);
    this.bindEvents();
    this.renderDayPills();
    this.updateLabels();
  }

  setBankHolidays(holidays: Map<string, string>): void {
    this.bankHolidays = holidays;
    this.renderDayPills();
    this.updateLabels();
  }

  getQuery(): TimeQuery {
    return {
      start: this.computeDate(),
      durationMins: this.durationMins,
    };
  }

  updateCounts(free: number, paid: number, restricted: number): void {
    const f = document.getElementById('count-free');
    const p = document.getElementById('count-paid');
    const r = document.getElementById('count-restr');
    if (f) f.textContent = String(free);
    if (p) p.textContent = String(paid);
    if (r) r.textContent = String(restricted);
  }

  private computeDate(): Date {
    if (this.isLiveNow) return new Date();
    const now = new Date();
    const nowUk = getUkLocalParts(now);
    // Anchor at UK midnight of today by subtracting current UK minutes from current UTC ms
    const ukMidnightMs = now.getTime() - (nowUk.minutesOfDay * 60_000 + now.getSeconds() * 1000 + now.getMilliseconds());
    const targetMs = ukMidnightMs + this.dayOffset * 86_400_000 + this.slotIndex * 15 * 60_000;
    return new Date(targetMs);
  }

  private syncToNow(emit: boolean): void {
    const uk = getUkLocalParts(new Date());
    this.dayOffset = 0;
    this.slotIndex = Math.floor(uk.minutesOfDay / 15);
    this.isLiveNow = true;
    this.rangeEl.value = String(this.slotIndex);
    this.renderDayPills();
    this.updateLabels();
    if (emit) this.onChange(this.getQuery());
  }

  private bindEvents(): void {
    this.rangeEl.addEventListener('input', () => {
      this.slotIndex = parseInt(this.rangeEl.value, 10);
      this.isLiveNow = false;
      this.updateLabels();
      this.onChange(this.getQuery());
    });

    const durBtns = document.querySelectorAll<HTMLButtonElement>('.dur-pill');
    durBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        this.durationMins = parseInt(btn.dataset.mins || '120', 10);
        durBtns.forEach((b) => b.classList.toggle('active', b === btn));
        this.updateLabels();
        this.onChange(this.getQuery());
      });
    });

    document.getElementById('jump-now-btn')?.addEventListener('click', () => {
      this.syncToNow(true);
    });

    document.getElementById('jump-eve-btn')?.addEventListener('click', () => {
      // Jump to 18:30 (slot 74) — the classic London evening free-kerbside threshold
      this.slotIndex = 74;
      this.isLiveNow = false;
      this.rangeEl.value = '74';
      this.updateLabels();
      this.onChange(this.getQuery());
    });

    this.collapseBtnEl.addEventListener('click', () => {
      const collapsed = this.dockBodyEl.classList.toggle('collapsed');
      this.collapseBtnEl.classList.toggle('rotated', collapsed);
      this.collapseBtnEl.setAttribute('aria-expanded', String(!collapsed));
    });
  }

  private renderDayPills(): void {
    const base = new Date();
    const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const frag = document.createDocumentFragment();

    for (let i = 0; i < 7; i++) {
      const d = new Date(base.getTime() + i * 86_400_000);
      const parts = getUkLocalParts(d);
      const isBh = this.bankHolidays.has(parts.dateKey);
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `day-pill${i === this.dayOffset ? ' active' : ''}${isBh ? ' is-bh' : ''}`;
      btn.textContent = i === 0 ? 'Today' : i === 1 ? 'Tmrw' : dayNames[parts.dayOfWeek];
      if (isBh) btn.title = this.bankHolidays.get(parts.dateKey) || 'UK Bank Holiday';

      btn.addEventListener('click', () => {
        this.dayOffset = i;
        this.isLiveNow = false;
        this.renderDayPills();
        this.updateLabels();
        this.onChange(this.getQuery());
      });
      frag.appendChild(btn);
    }

    this.dayPillsEl.innerHTML = '';
    this.dayPillsEl.appendChild(frag);
  }

  private updateLabels(): void {
    const dt = this.computeDate();
    const uk = getUkLocalParts(dt);
    const hh = String(uk.hour).padStart(2, '0');
    const mm = String(uk.minute).padStart(2, '0');
    const timeStr = `${hh}:${mm}`;
    this.rangeValEl.textContent = timeStr;

    const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const dayPrefix = this.dayOffset === 0 ? 'Today' : this.dayOffset === 1 ? 'Tomorrow' : dayNames[uk.dayOfWeek];
    const durText =
      this.durationMins >= 720
        ? 'Overnight'
        : this.durationMins >= 60
          ? `${this.durationMins / 60}h`
          : `${this.durationMins}m`;

    this.datetimeLabelEl.textContent = this.isLiveNow
      ? `Now (${timeStr} UK) · ${durText}`
      : `${dayPrefix} ${timeStr} UK · ${durText}`;

    const bhName = this.bankHolidays.get(uk.dateKey);
    if (bhName) {
      this.bhBadgeEl.textContent = `Bank Holiday`;
      this.bhBadgeEl.title = bhName;
      this.bhBadgeEl.classList.remove('hidden');
    } else {
      this.bhBadgeEl.classList.add('hidden');
    }
  }
}
