import type { EvaluationResult, ParkingSpot, TimeQuery } from '../types';

export interface ScheduleWindow {
  /** 0 = Sun, 1 = Mon, ..., 6 = Sat */
  days: number[];
  /** Minutes from midnight [0, 1440] */
  startMin: number;
  endMin: number;
}

export interface UkLocalParts {
  dateKey: string; // YYYY-MM-DD in Europe/London
  dayOfWeek: number; // 0 = Sun ... 6 = Sat
  minutesOfDay: number; // 0 .. 1439
  hour: number;
  minute: number;
}

const DAY_INDEX: Record<string, number> = {
  sun: 0,
  sunday: 0,
  mon: 1,
  monday: 1,
  tue: 2,
  tues: 2,
  tuesday: 2,
  wed: 3,
  weds: 3,
  wednesday: 3,
  thu: 4,
  thur: 4,
  thurs: 4,
  thursday: 4,
  fri: 5,
  friday: 5,
  sat: 6,
  saturday: 6,
};

const WEEKDAY_FMT = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Europe/London',
  weekday: 'short',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

export function getUkLocalParts(date: Date): UkLocalParts {
  const parts = WEEKDAY_FMT.formatToParts(date);
  let weekday = 'Mon';
  let year = '2026';
  let month = '01';
  let day = '01';
  let hour = 0;
  let minute = 0;

  for (const p of parts) {
    if (p.type === 'weekday') weekday = p.value.toLowerCase().slice(0, 3);
    else if (p.type === 'year') year = p.value;
    else if (p.type === 'month') month = p.value;
    else if (p.type === 'day') day = p.value;
    else if (p.type === 'hour') hour = parseInt(p.value, 10) % 24;
    else if (p.type === 'minute') minute = parseInt(p.value, 10);
  }

  return {
    dateKey: `${year}-${month}-${day}`,
    dayOfWeek: DAY_INDEX[weekday] ?? 1,
    minutesOfDay: hour * 60 + minute,
    hour,
    minute,
  };
}

export function formatUkTime(date: Date): string {
  const p = getUkLocalParts(date);
  return `${String(p.hour).padStart(2, '0')}:${String(p.minute).padStart(2, '0')}`;
}

export function formatUkDayTime(date: Date, referenceDate?: Date): string {
  const p = getUkLocalParts(date);
  const time = `${String(p.hour).padStart(2, '0')}:${String(p.minute).padStart(2, '0')}`;
  if (referenceDate) {
    const ref = getUkLocalParts(referenceDate);
    if (ref.dateKey === p.dateKey) return `today at ${time}`;
    const tomorrow = getUkLocalParts(new Date(referenceDate.getTime() + 86_400_000));
    if (tomorrow.dateKey === p.dateKey) return `tomorrow at ${time}`;
  }
  const dayNames = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  return `${dayNames[p.dayOfWeek]} at ${time}`;
}

function expandDaySpec(spec: string): number[] {
  const cleaned = spec.toLowerCase().trim();
  if (!cleaned) return [];
  if (cleaned === 'daily' || cleaned === 'every day' || cleaned === 'all days') {
    return [0, 1, 2, 3, 4, 5, 6];
  }

  const days = new Set<number>();
  const parts = cleaned.split(/\s*(?:&|,|\band\b)\s*/);
  for (const part of parts) {
    const rangeMatch = part.match(/^([a-z]+)\s*[-–to]+\s*([a-z]+)$/);
    if (rangeMatch) {
      const start = DAY_INDEX[rangeMatch[1]];
      const end = DAY_INDEX[rangeMatch[2]];
      if (start !== undefined && end !== undefined) {
        let cur = start;
        for (let i = 0; i < 7; i++) {
          days.add(cur);
          if (cur === end) break;
          cur = (cur + 1) % 7;
        }
      }
      continue;
    }
    const single = DAY_INDEX[part.trim()];
    if (single !== undefined) days.add(single);
  }
  return Array.from(days).sort((a, b) => a - b);
}

function parseTimeToMins(raw: string): number | null {
  const m = raw.trim().match(/^(\d{1,2})[:.](\d{2})$/);
  if (!m) return null;
  const h = parseInt(m[1], 10);
  const min = parseInt(m[2], 10);
  if (h === 24 && min === 0) return 1440;
  if (h < 0 || h > 23 || min < 0 || min > 59) return null;
  return h * 60 + min;
}

/**
 * Parses UK council & OSM operating-hour strings such as:
 * - "mon-fri 08:30-18:30"
 * - "mon-fri 08:30-18:30, sat 08:30-13:30"
 * - "mon-fri 08:30-23:00 & sat-sun at any time"
 * - "at any time" / "24/7"
 */
export function parseTimesOfOperation(raw: string | undefined | null): ScheduleWindow[] {
  if (!raw) return [];
  const norm = raw.toLowerCase().replace(/\s+/g, ' ').trim();
  if (!norm || norm === 'n/a' || norm === 'none' || norm === 'unknown') return [];

  if (
    norm === 'at any time' ||
    norm === 'any time' ||
    norm === '24/7' ||
    norm === '24 hours' ||
    norm === 'always'
  ) {
    return [{ days: [0, 1, 2, 3, 4, 5, 6], startMin: 0, endMin: 1440 }];
  }

  const windows: ScheduleWindow[] = [];
  // Split into clauses separated by comma, semicolon, or "&" when followed by a day token
  const clauses = norm.split(/\s*(?:,|;|(?=&\s*(?:mon|tue|wed|thu|fri|sat|sun)))\s*/);

  for (let clause of clauses) {
    clause = clause.replace(/^&\s*/, '').trim();
    if (!clause) continue;

    // Pattern 1: "<days> at any time"
    const anyTimeMatch = clause.match(/^([a-z\s,&-]+?)\s+at any time$/);
    if (anyTimeMatch) {
      const days = expandDaySpec(anyTimeMatch[1]);
      if (days.length > 0) {
        windows.push({ days, startMin: 0, endMin: 1440 });
      }
      continue;
    }

    // Pattern 2: "<days> HH:MM-HH:MM" (supports multiple time ranges per day group)
    const timeRanges = [...clause.matchAll(/(\d{1,2}[:.]\d{2})\s*[-–to]+\s*(\d{1,2}[:.]\d{2})/g)];
    if (timeRanges.length > 0) {
      const firstIdx = timeRanges[0].index ?? 0;
      const dayText = clause.slice(0, firstIdx).trim();
      const days = dayText ? expandDaySpec(dayText) : [0, 1, 2, 3, 4, 5, 6];
      if (days.length === 0) continue;

      for (const match of timeRanges) {
        const startMin = parseTimeToMins(match[1]);
        const endMin = parseTimeToMins(match[2]);
        if (startMin === null || endMin === null) continue;
        if (endMin > startMin) {
          windows.push({ days, startMin, endMin });
        } else if (endMin < startMin) {
          // Overnight control window (e.g., 22:00-06:00)
          windows.push({ days, startMin, endMin: 1440 });
          const nextDays = days.map((d) => (d + 1) % 7);
          windows.push({ days: nextDays, startMin: 0, endMin });
        }
      }
    }
  }

  return windows;
}

export function isControlledAtInstant(windows: ScheduleWindow[], date: Date): boolean {
  if (windows.length === 0) return false;
  const parts = getUkLocalParts(date);
  for (const w of windows) {
    if (w.days.includes(parts.dayOfWeek)) {
      if (parts.minutesOfDay >= w.startMin && parts.minutesOfDay < w.endMin) {
        return true;
      }
    }
  }
  return false;
}

/**
 * Samples a stay interval in 15-minute increments to find whether any part overlaps
 * a controlled window, and also computes when the next restriction starts or ends.
 */
function analyzeStay(
  windows: ScheduleWindow[],
  start: Date,
  durationMins: number
): {
  anyControlled: boolean;
  allControlled: boolean;
  startsControlled: boolean;
  freeUntil?: Date;
  restrictionEndsAt?: Date;
} {
  if (windows.length === 0) {
    return { anyControlled: false, allControlled: false, startsControlled: false };
  }

  const stepMs = 15 * 60_000;
  const steps = Math.max(1, Math.ceil(durationMins / 15));
  let anyControlled = false;
  let allControlled = true;
  let startsControlled = false;

  for (let i = 0; i < steps; i++) {
    const t = new Date(start.getTime() + i * stepMs);
    const active = isControlledAtInstant(windows, t);
    if (i === 0) startsControlled = active;
    if (active) anyControlled = true;
    else allControlled = false;
  }

  // Look ahead up to 72 hours (in 15-min steps) to find next boundary transition
  const maxLookaheadSteps = 72 * 4;
  let freeUntil: Date | undefined;
  let restrictionEndsAt: Date | undefined;

  if (!startsControlled) {
    for (let i = 1; i <= maxLookaheadSteps; i++) {
      const t = new Date(start.getTime() + i * stepMs);
      if (isControlledAtInstant(windows, t)) {
        freeUntil = t;
        break;
      }
    }
  } else {
    for (let i = 1; i <= maxLookaheadSteps; i++) {
      const t = new Date(start.getTime() + i * stepMs);
      if (!isControlledAtInstant(windows, t)) {
        restrictionEndsAt = t;
        break;
      }
    }
  }

  return { anyControlled, allControlled, startsControlled, freeUntil, restrictionEndsAt };
}

function classifyRestrictionKind(raw: string):
  | 'paid'
  | 'paid-shared'
  | 'permit'
  | 'disabled'
  | 'ev'
  | 'loading'
  | 'dedicated-other'
  | 'free-general' {
  const r = raw.toLowerCase();
  if (r.includes('disabled') || r.includes('blue badge')) return 'disabled';
  if (r.includes('electric') || r.includes('ev charging') || r.includes('recharging')) return 'ev';
  if (r.includes('solo motorcycle') || r.includes('bicycle') || r.includes('cycle') || r.includes('bus') || r.includes('taxi') || r.includes('car club') || r.includes('ambulance') || r.includes('doctor') || r.includes('diplomatic')) {
    return 'dedicated-other';
  }
  if (r.includes('loading')) return 'loading';
  if (r.includes('paid-for') && r.includes('permit')) return 'paid-shared';
  if (r.includes('paid-for') || r.includes('pay and display') || r.includes('pay by phone')) return 'paid';
  if (r.includes('permit') || r.includes('resident')) return 'permit';
  if (r.includes('free')) return 'free-general';
  return 'permit';
}

export function evaluateSpot(
  spot: ParkingSpot,
  query: TimeQuery,
  bankHolidays: Map<string, string>
): EvaluationResult {
  const startParts = getUkLocalParts(query.start);
  const bankHolidayName = bankHolidays.get(startParts.dateKey);
  const isBankHoliday = Boolean(bankHolidayName);
  const bhSuffix = isBankHoliday
    ? ` Note: ${bankHolidayName} (UK Bank Holiday) — check local signs for holiday rules.`
    : '';

  // 1. Live bay suspension overrides everything
  if (spot.suspended) {
    return {
      status: 'suspended',
      badge: 'Suspended',
      headline: 'Bay currently suspended — do not park',
      detail: `${spot.suspensionNote || 'Active council parking suspension reported for this bay.'} Always inspect yellow suspension signs on site.`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // 2. Off-street car parks (TfL or OSM)
  if (spot.category === 'car-park') {
    if (spot.fee === 'no') {
      return {
        status: 'free',
        badge: 'Free Car Park',
        headline: 'Free off-street car park',
        detail: `Marked free in ${spot.source === 'tfl' ? 'TfL' : 'OpenStreetMap'} data.${spot.maximumStay ? ` Max stay: ${spot.maximumStay}.` : ''}${bhSuffix}`,
        isBankHoliday,
        bankHolidayName,
      };
    }
    if (spot.fee === 'yes' || spot.source === 'tfl') {
      return {
        status: 'paid',
        badge: spot.source === 'tfl' ? 'TfL Car Park' : 'Paid Car Park',
        headline: 'Paid off-street car park',
        detail: `${spot.tariff ? spot.tariff : 'Standard off-street tariff applies.'}${spot.timesOfOperation ? ` Hours: ${spot.timesOfOperation}.` : ''}${bhSuffix}`,
        isBankHoliday,
        bankHolidayName,
      };
    }
    return {
      status: 'unknown',
      badge: 'Car Park',
      headline: 'Off-street car park (check tariff)',
      detail: `Tariff not listed in OpenStreetMap — check entrance boards on arrival.${spot.spaces ? ` Capacity: ~${spot.spaces} spaces.` : ''}${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // 3. Dedicated EV chargers from OSM
  if (spot.category === 'ev' && spot.source === 'osm') {
    return {
      status: 'ev',
      badge: 'EV Charger',
      headline: 'EV charging point',
      detail: `${spot.subtitle || 'Public EV chargepoint'} (OpenStreetMap). Parking while actively charging only.${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // 4. Dedicated Blue Badge from OSM
  if (spot.category === 'disabled' && spot.source === 'osm') {
    return {
      status: 'disabled',
      badge: 'Blue Badge',
      headline: 'Disabled / Blue Badge parking',
      detail: `Blue Badge holders only.${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // 5. Kerbside bays with formal restriction rules (Camden / future council adapters)
  const kind = classifyRestrictionKind(spot.restrictionRaw);
  const windows = parseTimesOfOperation(spot.timesOfOperation);
  const stay = analyzeStay(windows, query.start, query.durationMins);
  const durLabel =
    query.durationMins >= 60
      ? `${(query.durationMins / 60).toFixed(query.durationMins % 60 === 0 ? 0 : 1)}h`
      : `${query.durationMins}m`;

  if (kind === 'disabled') {
    return {
      status: 'disabled',
      badge: 'Blue Badge',
      headline: 'Disabled Blue Badge bay',
      detail: `Reserved for Blue Badge holders (${spot.timesOfOperation || 'check sign'}).${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  if (kind === 'ev') {
    return {
      status: 'ev',
      badge: 'EV Charging',
      headline: 'EV charging bay',
      detail: `Electric vehicles actively charging (${spot.timesOfOperation || 'at any time'}).${spot.maximumStay && spot.maximumStay !== 'N/A' ? ` Max stay: ${spot.maximumStay}.` : ''}${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  if (kind === 'dedicated-other') {
    return {
      status: 'restricted',
      badge: 'Restricted',
      headline: `${spot.subtitle || spot.restrictionRaw}`,
      detail: `Dedicated bay (${spot.timesOfOperation || 'at any time'}) — not available for general car parking.${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // No parseable schedule -> conservative unknown/paid/restricted fallback
  if (windows.length === 0) {
    if (kind === 'free-general') {
      return {
        status: 'free',
        badge: 'Free',
        headline: 'Free parking bay',
        detail: `No paid controls listed. Always verify street signs.${bhSuffix}`,
        isBankHoliday,
        bankHolidayName,
      };
    }
    return {
      status: kind === 'paid' || kind === 'paid-shared' ? 'paid' : 'restricted',
      badge: kind === 'paid' || kind === 'paid-shared' ? 'Paid' : 'Restricted',
      headline: `${spot.subtitle || spot.restrictionRaw}`,
      detail: `Operating hours unavailable — check street signage.${bhSuffix}`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // Outside controlled hours for the ENTIRE requested stay -> FREE!
  if (!stay.anyControlled) {
    const untilText = stay.freeUntil
      ? ` Free until ${formatUkDayTime(stay.freeUntil, query.start)}.`
      : '';
    return {
      status: 'free',
      badge: 'Free Now',
      headline: `Free for your full ${durLabel} stay`,
      detail: `Controls (${spot.timesOfOperation}) are inactive during your stay.${untilText}${bhSuffix}`,
      freeUntil: stay.freeUntil,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // Paid or shared paid/permit bay overlapping controlled hours
  if (kind === 'paid' || kind === 'paid-shared') {
    const transitionText = !stay.startsControlled && stay.freeUntil
      ? `Free at arrival, then paid from ${formatUkTime(stay.freeUntil)}.`
      : stay.restrictionEndsAt
        ? `Paid controls end ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
        : `Controlled: ${spot.timesOfOperation}.`;
    return {
      status: 'paid',
      badge: 'Paid',
      headline: `Paid bay during your ${durLabel} stay`,
      detail: `${transitionText}${spot.maximumStay && spot.maximumStay !== 'N/A' ? ` Max stay: ${spot.maximumStay}.` : ''}${bhSuffix}`,
      freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
      restrictionEndsAt: stay.restrictionEndsAt,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // Loading bay overlapping loading hours
  if (kind === 'loading') {
    const endsText = stay.restrictionEndsAt
      ? ` Loading hours end ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
      : '';
    return {
      status: 'restricted',
      badge: 'Loading Only',
      headline: 'Loading bay active during your stay',
      detail: `Loading only (${spot.timesOfOperation}).${endsText}${bhSuffix}`,
      restrictionEndsAt: stay.restrictionEndsAt,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // Resident / Permit holders only overlapping controlled hours
  const endsText = stay.restrictionEndsAt
    ? ` Free after ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
    : '';
  const freeAtStartNote = !stay.startsControlled && stay.freeUntil
    ? `Free until ${formatUkTime(stay.freeUntil)}, then permit required.`
    : `Controlled ${spot.timesOfOperation}.${endsText}`;

  return {
    status: 'restricted',
    badge: 'Permit Only',
    headline: 'Permit holders only during stay',
    detail: `${freeAtStartNote}${bhSuffix}`,
    freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
    restrictionEndsAt: stay.restrictionEndsAt,
    isBankHoliday,
    bankHolidayName,
  };
}

/**
 * Evaluates whether a Controlled Parking Zone polygon is currently active.
 */
export function isCpzActive(timesOfOperation: string, start: Date): boolean {
  const windows = parseTimesOfOperation(timesOfOperation);
  return isControlledAtInstant(windows, start);
}
