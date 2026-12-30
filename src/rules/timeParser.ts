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
  sundays: 0,
  mon: 1,
  monday: 1,
  mondays: 1,
  tue: 2,
  tues: 2,
  tuesday: 2,
  tuesdays: 2,
  wed: 3,
  weds: 3,
  wednesday: 3,
  wednesdays: 3,
  thu: 4,
  thur: 4,
  thurs: 4,
  thursday: 4,
  thursdays: 4,
  fri: 5,
  friday: 5,
  fridays: 5,
  sat: 6,
  saturday: 6,
  saturdays: 6,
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
  const cleaned = spec
    .toLowerCase()
    .replace(/\([^)]*\)/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned) return [];
  if (cleaned === 'daily' || cleaned === 'every day' || cleaned === 'all days') {
    return [0, 1, 2, 3, 4, 5, 6];
  }

  const days = new Set<number>();
  const parts = cleaned.split(/\s*(?:&|,|\band\b|\/)\s*/);
  for (const part of parts) {
    const trimmed = part.trim();
    const rangeMatch = trimmed.match(/^([a-z]+)\s*(?:-|–|\bto\b)\s*([a-z]+)$/);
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
    const single = DAY_INDEX[trimmed];
    if (single !== undefined) days.add(single);
  }
  return Array.from(days).sort((a, b) => a - b);
}

function parseTimeToken(raw: string): number | null {
  const s = raw.toLowerCase().trim();
  if (s === 'noon' || s === '12 noon' || s === '12noon' || s === 'midday') return 12 * 60;
  if (s === 'midnight') return 24 * 60;

  const m12 = s.match(/^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)$/);
  if (m12) {
    let h = parseInt(m12[1], 10);
    const min = m12[2] ? parseInt(m12[2], 10) : 0;
    const ampm = m12[3];
    if (h < 1 || h > 12 || min < 0 || min > 59) return null;
    if (ampm === 'am') {
      if (h === 12) h = 0;
    } else if (h !== 12) {
      h += 12;
    }
    return h * 60 + min;
  }

  const m24 = s.match(/^(\d{1,2})[:.](\d{2})$/);
  if (m24) {
    const h = parseInt(m24[1], 10);
    const min = parseInt(m24[2], 10);
    if (h === 24 && min === 0) return 1440;
    if (h < 0 || h > 23 || min < 0 || min > 59) return null;
    return h * 60 + min;
  }

  return null;
}

const TIME_TOKEN_SRC = '(?:12\\s*noon|noon|midday|midnight|\\d{1,2}(?:[:.]\\d{2})?\\s*(?:am|pm)|\\d{1,2}[:.]\\d{2})';
const TIME_RANGE_RE = new RegExp(`(${TIME_TOKEN_SRC})\\s*(?:-|–|\\bto\\b)\\s*(${TIME_TOKEN_SRC})`, 'gi');

/**
 * Parses UK council & OSM operating-hour strings such as:
 * - "mon-fri 08:30-18:30, sat 08:30-13:30"
 * - "Monday - Friday 10am - noon"
 * - "Monday to Saturday 8.30am to 6.30pm"
 * - "mon-fri 08:30-23:00 & sat-sun at any time"
 * - "at any time" / "24/7"
 */
export function parseTimesOfOperation(raw: string | undefined | null): ScheduleWindow[] {
  if (!raw) return [];
  const norm = raw
    .toLowerCase()
    .replace(/\([^)]*\)/g, ' ')
    .replace(/\bto(\d)/g, 'to $1')
    .replace(
      /\b(\d{1,2}(?:[:.]\d{2})?)\s*(-|–|\bto\b)\s*(\d{1,2}(?:[:.]\d{2})?)\s*(am|pm)\b/g,
      (_m, t1: string, sep: string, t2: string, ap: string) => {
        const h1 = parseInt(t1.split(/[:.]/)[0], 10);
        const h2 = parseInt(t2.split(/[:.]/)[0], 10);
        const ap1 = ap === 'pm' && h1 > h2 && h1 < 12 ? 'am' : ap;
        return `${t1}${ap1} ${sep} ${t2}${ap}`;
      }
    )
    .replace(/\s+/g, ' ')
    .trim();
  if (!norm || norm === 'n/a' || norm === 'none' || norm === 'unknown') return [];

  if (
    norm === 'at any time' ||
    norm === 'at all times' ||
    norm === 'any time' ||
    norm === '24/7' ||
    norm === '24 hours' ||
    norm === 'always'
  ) {
    return [{ days: [0, 1, 2, 3, 4, 5, 6], startMin: 0, endMin: 1440 }];
  }

  const windows: ScheduleWindow[] = [];
  let lastDays: number[] = [0, 1, 2, 3, 4, 5, 6];

  // Split into clauses separated by comma, semicolon, or sentence break; then split
  // "<days> <time> and <days> <time>" WITHOUT splitting "<day> and <day> <time>".
  const rawClauses = norm.split(/\s*(?:,|;|\.\s+)\s*/);
  const clauses: string[] = [];
  for (const rc of rawClauses) {
    const subParts = rc.split(
      /(?<=(?:am|pm|noon|midday|midnight|any time|all times|\d{2}))\s+(?:(?:&|\band\b)\s+)?(?=(?:mon(?:day)?s?|tue(?:s(?:day)?)?s?|wed(?:s|nesday)?s?|thu(?:r(?:s(?:day)?)?)?s?|fri(?:day)?s?|sat(?:urday)?s?|sun(?:day)?s?)\b)/
    );
    for (const sp of subParts) {
      if (sp.trim()) clauses.push(sp.trim());
    }
  }

  for (let clause of clauses) {
    clause = clause.replace(/^(?:&|\band\b)\s*/, '').trim();
    if (!clause) continue;

    // Pattern 1: "<days> at any time" / "<days> at all times"
    const anyTimeMatch = clause.match(/^([a-z\s,&/-]+?)\s+at (?:any|all) time(?:s)?$/);
    if (anyTimeMatch) {
      const days = expandDaySpec(anyTimeMatch[1]);
      if (days.length > 0) {
        lastDays = days;
        windows.push({ days, startMin: 0, endMin: 1440 });
      }
      continue;
    }

    // Pattern 2: "<days> <time>-<time>" (supports "and <time>-<time>" inheriting previous days)
    TIME_RANGE_RE.lastIndex = 0;
    const timeRanges = [...clause.matchAll(TIME_RANGE_RE)];
    if (timeRanges.length > 0) {
      const firstIdx = timeRanges[0].index ?? 0;
      const dayText = clause
        .slice(0, firstIdx)
        .replace(/[:,]+\s*$/g, '')
        .replace(/\b(?:from|between|on|operating|hours|days)\b/g, ' ')
        .replace(/\band\s*$/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();

      let days: number[];
      if (dayText) {
        const parsedDays = expandDaySpec(dayText);
        if (parsedDays.length > 0) {
          days = parsedDays;
          lastDays = parsedDays;
        } else {
          // Non-day filler words only (e.g. "and", "between") -> inherit lastDays
          days = lastDays;
        }
      } else {
        days = lastDays;
      }

      for (const match of timeRanges) {
        const startMin = parseTimeToken(match[1]);
        const endMin = parseTimeToken(match[2]);
        if (startMin === null || endMin === null) continue;
        if (endMin > startMin) {
          windows.push({ days, startMin, endMin });
        } else if (startMin === 0 && endMin === 0) {
          windows.push({ days, startMin: 0, endMin: 1440 });
        } else if (endMin < startMin) {
          windows.push({ days, startMin, endMin: 1440 });
          const nextDays = days.map((d) => (d + 1) % 7);
          windows.push({ days: nextDays, startMin: 0, endMin });
        }
      }
    } else {
      const onlyDays = expandDaySpec(clause.replace(/[:,]+$/g, ''));
      if (onlyDays.length > 0) {
        lastDays = onlyDays;
      }
    }
  }

  return windows;
}

export function isControlledAtInstant(
  windows: ScheduleWindow[],
  date: Date,
  bankHolidays?: Map<string, string>,
  bankHolidayFree = false
): boolean {
  if (windows.length === 0) return false;
  const parts = getUkLocalParts(date);
  if (bankHolidayFree && bankHolidays?.has(parts.dateKey)) {
    return false;
  }
  for (const w of windows) {
    if (w.days.includes(parts.dayOfWeek)) {
      if (parts.minutesOfDay >= w.startMin && parts.minutesOfDay < w.endMin) {
        return true;
      }
    }
  }
  return false;
}

function refineTransitionMinute(
  windows: ScheduleWindow[],
  lowMs: number,
  highMs: number,
  targetActive: boolean,
  bankHolidays: Map<string, string>,
  bankHolidayFree: boolean
): Date {
  // Binary-search within the single 15-min crossing interval to exact 1-minute precision (<= 4 steps)
  let lo = lowMs;
  let hi = highMs;
  for (let i = 0; i < 4 && hi - lo > 60_000; i++) {
    const mid = Math.floor((lo + hi) / 120_000) * 60_000;
    if (mid <= lo || mid >= hi) break;
    const active = isControlledAtInstant(windows, new Date(mid), bankHolidays, bankHolidayFree);
    if (active === targetActive) {
      hi = mid;
    } else {
      lo = mid;
    }
  }
  return new Date(Math.round(hi / 60_000) * 60_000);
}

function analyzeStay(
  windows: ScheduleWindow[],
  start: Date,
  durationMins: number,
  bankHolidays: Map<string, string>,
  bankHolidayFree: boolean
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

  const startMs = Math.floor(start.getTime() / 60_000) * 60_000;
  const endMs = startMs + durationMins * 60_000;
  const stepMs = 15 * 60_000;
  const steps = Math.max(1, Math.ceil(durationMins / 15));
  let anyControlled = false;
  let allControlled = true;
  let startsControlled = false;

  for (let i = 0; i < steps; i++) {
    const tMs = Math.min(startMs + i * stepMs, Math.max(startMs, endMs - 60_000));
    const active = isControlledAtInstant(windows, new Date(tMs), bankHolidays, bankHolidayFree);
    if (i === 0) startsControlled = active;
    if (active) anyControlled = true;
    else allControlled = false;
  }

  const maxLookaheadSteps = 72 * 4;
  let freeUntil: Date | undefined;
  let restrictionEndsAt: Date | undefined;

  if (!startsControlled) {
    for (let i = 1; i <= maxLookaheadSteps; i++) {
      const tMs = startMs + i * stepMs;
      if (isControlledAtInstant(windows, new Date(tMs), bankHolidays, bankHolidayFree)) {
        freeUntil = refineTransitionMinute(
          windows,
          tMs - stepMs,
          tMs,
          true,
          bankHolidays,
          bankHolidayFree
        );
        break;
      }
    }
    if (freeUntil && freeUntil.getTime() < endMs) {
      anyControlled = true;
      allControlled = false;
    }
  } else {
    for (let i = 1; i <= maxLookaheadSteps; i++) {
      const tMs = startMs + i * stepMs;
      if (!isControlledAtInstant(windows, new Date(tMs), bankHolidays, bankHolidayFree)) {
        restrictionEndsAt = refineTransitionMinute(
          windows,
          tMs - stepMs,
          tMs,
          false,
          bankHolidays,
          bankHolidayFree
        );
        break;
      }
    }
    if (restrictionEndsAt && restrictionEndsAt.getTime() < endMs) {
      allControlled = false;
    }
  }

  return { anyControlled, allControlled, startsControlled, freeUntil, restrictionEndsAt };
}

export function parseMaxStayMinutes(text?: string): number | null {
  if (!text) return null;
  const s = text.trim();
  const isoMatch = s.match(/^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$/i);
  if (isoMatch && (isoMatch[1] || isoMatch[2] || isoMatch[3])) {
    const days = parseInt(isoMatch[1] || '0', 10);
    const hrs = parseInt(isoMatch[2] || '0', 10);
    const mins = parseInt(isoMatch[3] || '0', 10);
    const total = days * 1440 + hrs * 60 + mins;
    return total > 0 ? total : null;
  }

  const hmMatch = s.match(/(\d+)\s*(?:h|hr|hrs|hour|hours)\s*(?:(\d+)\s*(?:m|min|mins|minute|minutes))?/i);
  if (hmMatch) {
    const hrs = parseInt(hmMatch[1], 10);
    const mins = hmMatch[2] ? parseInt(hmMatch[2], 10) : 0;
    const total = hrs * 60 + mins;
    return total > 0 ? total : null;
  }

  const decHourMatch = s.match(/(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours)\b/i);
  if (decHourMatch) {
    const val = parseFloat(decHourMatch[1]);
    return val > 0 ? Math.round(val * 60) : null;
  }

  const minMatch = s.match(/(\d+)\s*(?:m|min|mins|minute|minutes)\b/i);
  if (minMatch) {
    const val = parseInt(minMatch[1], 10);
    return val > 0 ? val : null;
  }

  return null;
}

function classifyRestrictionKind(raw: string):
  | 'paid'
  | 'paid-shared'
  | 'permit'
  | 'no-waiting'
  | 'limited-waiting'
  | 'disabled'
  | 'ev'
  | 'loading'
  | 'dedicated-other'
  | 'free-uncontrolled'
  | 'free-general' {
  const r = raw.toLowerCase();
  if (r === 'free-uncontrolled-street') return 'free-uncontrolled';
  if (r.includes('disabled') || r.includes('blue badge')) return 'disabled';
  if (r.includes('electric') || r.includes('ev charging') || r.includes('recharging')) return 'ev';
  if (
    r.includes('solo motorcycle') ||
    r.includes('bicycle') ||
    r.includes('cycle') ||
    r.includes('bus') ||
    r.includes('taxi') ||
    r.includes('car club') ||
    r.includes('ambulance') ||
    r.includes('doctor') ||
    r.includes('diplomatic')
  ) {
    return 'dedicated-other';
  }
  if (r.includes('loading')) return 'loading';
  if (
    r.includes('no waiting') ||
    r.includes('no stopping') ||
    r.includes('yellow line') ||
    r.includes('red line') ||
    r.includes('clearway') ||
    r.includes('keep clear')
  ) {
    return 'no-waiting';
  }
  if (r.includes('limited waiting') || r.includes('waiting limited')) return 'limited-waiting';
  if (r.includes('paid-for') && r.includes('permit')) return 'paid-shared';
  if (r.includes('paid-for') || r.includes('pay and display') || r.includes('pay by phone')) return 'paid';
  if (r.includes('permit') || r.includes('resident') || r.includes('cpz')) return 'permit';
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
  const bhFree = Boolean(spot.bankHolidayFree);
  const bhSuffix = isBankHoliday
    ? bhFree
      ? ` ${bankHolidayName} (UK Bank Holiday) — council confirms this zone is FREE on Bank Holidays.`
      : ` Note: ${bankHolidayName} (UK Bank Holiday) — check local signs for holiday rules.`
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

  // 2. Uncontrolled residential street (outside CPZ!)
  const kind = classifyRestrictionKind(spot.restrictionRaw);
  if (kind === 'free-uncontrolled') {
    return {
      status: 'free',
      badge: 'Free Street',
      headline: 'Free all day — outside CPZ',
      detail: `Confirmed outside council Controlled Parking Zones. Watch for junction double-yellow lines, driveways, and temporary signage.`,
      isBankHoliday,
      bankHolidayName,
    };
  }

  // 3. Off-street car parks (TfL, Richmond Council, or OSM)
  if (spot.category === 'car-park') {
    if (spot.fee === 'no') {
      return {
        status: 'free',
        badge: 'Free Car Park',
        headline: 'Free off-street car park',
        detail: `Marked free in ${spot.source === 'tfl' ? 'TfL' : spot.source === 'richmond' ? 'Richmond Council' : 'OpenStreetMap'} data.${spot.maximumStay ? ` Max stay: ${spot.maximumStay}.` : ''}${bhSuffix}`,
        isBankHoliday,
        bankHolidayName,
      };
    }
    if (spot.fee === 'yes' || spot.source === 'tfl' || spot.source === 'richmond') {
      return {
        status: 'paid',
        badge:
          spot.source === 'tfl'
            ? 'TfL Car Park'
            : spot.source === 'richmond'
              ? 'Council Car Park'
              : 'Paid Car Park',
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

  // 4. Dedicated EV chargers from OSM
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

  // 5. Dedicated Blue Badge from OSM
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

  // 6. Kerbside bays & street-level CPZ roads
  const windows = parseTimesOfOperation(spot.timesOfOperation);
  const stay = analyzeStay(windows, query.start, query.durationMins, bankHolidays, bhFree);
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

  if (windows.length === 0) {
    if (kind === 'free-general') {
      return {
        status: 'free',
        badge: 'Free',
        headline: 'Free parking',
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

  const isStreetGuide = spot.category === 'street-zone';
  const streetCaveat = isStreetGuide
    ? ' CPZ zone estimate — individual bays may have stricter permit hours; check street sign or Street View.'
    : '';

  // Outside controlled hours (or Bank Holiday free!) for ENTIRE stay -> FREE!
  if (!stay.anyControlled) {
    const untilText = stay.freeUntil
      ? ` Free until ${formatUkDayTime(stay.freeUntil, query.start)}.`
      : '';
    return {
      status: 'free',
      badge: isBankHoliday && bhFree ? 'Free (Bank Hol)' : isStreetGuide ? 'Free (Zone Guide)' : 'Free Now',
      headline:
        isBankHoliday && bhFree
          ? `Free today — Bank Holiday exemption`
          : `Free for your full ${durLabel} stay`,
      detail: `Controls (${spot.timesOfOperation}) are inactive during your stay.${untilText}${bhSuffix}${streetCaveat}`,
      freeUntil: stay.freeUntil,
      isBankHoliday,
      bankHolidayName,
    };
  }

  if (kind === 'no-waiting') {
    const isNoStopping = spot.restrictionRaw.toLowerCase().includes('no stopping');
    const endsText = stay.restrictionEndsAt
      ? ` Ends ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
      : '';
    const freeAtStartNote =
      !stay.startsControlled && stay.freeUntil
        ? `Free until ${formatUkTime(stay.freeUntil)}, then restriction applies.`
        : `Active ${spot.timesOfOperation}.${endsText}`;
    return {
      status: 'restricted',
      badge: isNoStopping ? 'No Stopping' : 'No Waiting',
      headline: 'No waiting / line restriction during stay',
      detail: `${freeAtStartNote}${bhSuffix}`,
      freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
      restrictionEndsAt: stay.restrictionEndsAt,
      isBankHoliday,
      bankHolidayName,
    };
  }

  if (kind === 'limited-waiting') {
    const maxMins = parseMaxStayMinutes(spot.maximumStay);
    const maxLabel =
      maxMins !== null
        ? maxMins % 60 === 0
          ? `${maxMins / 60}h`
          : maxMins < 60
            ? `${maxMins}m`
            : `${Math.floor(maxMins / 60)}h ${maxMins % 60}m`
        : '';
    if (maxMins !== null && query.durationMins <= maxMins) {
      return {
        status: 'free',
        badge: `Free (Max ${maxLabel})`,
        headline: `Free limited stay (max ${maxLabel})`,
        detail: `Within the ${spot.maximumStay || maxLabel} limit during ${spot.timesOfOperation}.${bhSuffix}`,
        freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
        isBankHoliday,
        bankHolidayName,
      };
    }
    return {
      status: 'restricted',
      badge: 'Limited Stay',
      headline: maxMins !== null ? `Stay exceeds max limit (${maxLabel})` : 'Limited waiting during your stay',
      detail: `${spot.maximumStay ? `Max stay: ${spot.maximumStay}. ` : ''}Controlled ${spot.timesOfOperation}.${bhSuffix}`,
      restrictionEndsAt: stay.restrictionEndsAt,
      isBankHoliday,
      bankHolidayName,
    };
  }

  if (kind === 'paid' || kind === 'paid-shared') {
    const transitionText =
      !stay.startsControlled && stay.freeUntil
        ? `Free at arrival, then paid from ${formatUkTime(stay.freeUntil)}.`
        : stay.restrictionEndsAt
          ? `Paid controls end ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
          : `Controlled: ${spot.timesOfOperation}.`;
    return {
      status: 'paid',
      badge: 'Paid',
      headline: `Paid bay during your ${durLabel} stay`,
      detail: `${transitionText}${spot.maximumStay && spot.maximumStay !== 'N/A' ? ` Max stay: ${spot.maximumStay}.` : ''}${bhSuffix}${streetCaveat}`,
      freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
      restrictionEndsAt: stay.restrictionEndsAt,
      isBankHoliday,
      bankHolidayName,
    };
  }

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

  const endsText = stay.restrictionEndsAt
    ? ` Free after ${formatUkDayTime(stay.restrictionEndsAt, query.start)}.`
    : '';
  const freeAtStartNote =
    !stay.startsControlled && stay.freeUntil
      ? `Free until ${formatUkTime(stay.freeUntil)}, then CPZ controls apply.`
      : `Controlled ${spot.timesOfOperation}.${endsText}`;

  return {
    status: 'restricted',
    badge: isStreetGuide ? `CPZ ${spot.cpz || 'Active'}` : 'Permit Only',
    headline: isStreetGuide ? `CPZ controlled during your stay` : 'Permit holders only during stay',
    detail: `${freeAtStartNote}${bhSuffix}${streetCaveat}`,
    freeUntil: !stay.startsControlled ? stay.freeUntil : undefined,
    restrictionEndsAt: stay.restrictionEndsAt,
    isBankHoliday,
    bankHolidayName,
  };
}

export function isCpzActive(timesOfOperation: string, start: Date): boolean {
  const windows = parseTimesOfOperation(timesOfOperation);
  return isControlledAtInstant(windows, start);
}
