import { describe, expect, it } from 'vitest';
import { evaluateSpot, parseTimesOfOperation } from './timeParser';
import type { ParkingSpot } from '../types';

const baseBay: ParkingSpot = {
  id: 'camden-1',
  source: 'camden',
  category: 'on-street',
  name: 'Fitzroy Street',
  subtitle: 'Paid-for Bay',
  lat: 51.5237,
  lon: -0.1401,
  restrictionRaw: 'paid-for',
  timesOfOperation: 'mon-fri 08:30-18:30, sat 08:30-13:30',
  maximumStay: '2 hours',
  cashlessCode: '13909',
};

describe('parseTimesOfOperation', () => {
  it('parses weekday + Saturday Camden schedule', () => {
    const w = parseTimesOfOperation('mon-fri 08:30-18:30, sat 08:30-13:30');
    expect(w).toHaveLength(2);
    expect(w[0]).toEqual({ days: [1, 2, 3, 4, 5], startMin: 510, endMin: 1110 });
    expect(w[1]).toEqual({ days: [6], startMin: 510, endMin: 810 });
  });

  it('parses Richmond 12-hour schedules with noon and dots', () => {
    const w1 = parseTimesOfOperation('Monday - Friday 10am - noon (Bank and Public holidays free)');
    expect(w1).toEqual([{ days: [1, 2, 3, 4, 5], startMin: 600, endMin: 720 }]);

    const w2 = parseTimesOfOperation('Monday to Saturday 8.30am to 6.30pm');
    expect(w2).toEqual([{ days: [1, 2, 3, 4, 5, 6], startMin: 510, endMin: 1110 }]);
  });

  it('parses combined "at any time" weekend clause', () => {
    const w = parseTimesOfOperation('mon-fri 08:30-23:00 & sat-sun at any time');
    expect(w).toHaveLength(2);
    expect(w[0].days).toEqual([1, 2, 3, 4, 5]);
    expect(w[1]).toEqual({ days: [0, 6], startMin: 0, endMin: 1440 });
  });

  it('parses 24/7 "at any time"', () => {
    const w = parseTimesOfOperation('at any time');
    expect(w).toEqual([{ days: [0, 1, 2, 3, 4, 5, 6], startMin: 0, endMin: 1440 }]);
  });

  it('parses Ealing Zone GP Gunnersbury Park multi-window schedule with "from"', () => {
    const w = parseTimesOfOperation('Monday to Friday from 9am to 10am and 2pm to 3pm.');
    expect(w).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 540, endMin: 600 },
      { days: [1, 2, 3, 4, 5], startMin: 840, endMin: 900 },
    ]);
  });

  it('parses Ealing Zone F typo "to10am" and inherits days across comma-separated windows', () => {
    const w = parseTimesOfOperation('Monday to Friday from 9am to10am, 3pm to 4pm and 6pm to 7pm');
    expect(w).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 540, endMin: 600 },
      { days: [1, 2, 3, 4, 5], startMin: 900, endMin: 960 },
      { days: [1, 2, 3, 4, 5], startMin: 1080, endMin: 1140 },
    ]);
  });

  it('parses Hounslow Brentford East weekday and weekend windows', () => {
    const w = parseTimesOfOperation('Monday to Friday 9am to 11am and 5pm to 7pm, Saturday and Sunday 2pm to 4pm');
    expect(w).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 540, endMin: 660 },
      { days: [1, 2, 3, 4, 5], startMin: 1020, endMin: 1140 },
      { days: [0, 6], startMin: 840, endMin: 960 },
    ]);
  });

  it('parses space-separated multi-day Ealing town-centre schedule', () => {
    const w = parseTimesOfOperation(
      'Monday to Thursday from 8:30am to 7:30pm Friday and Saturday from 8:30am to 11pm Sunday from 10am to 4pm'
    );
    expect(w).toEqual([
      { days: [1, 2, 3, 4], startMin: 510, endMin: 1170 },
      { days: [5, 6], startMin: 510, endMin: 1380 },
      { days: [0], startMin: 600, endMin: 960 },
    ]);
  });

  it('parses space-separated weekday + Sunday Ealing schedule', () => {
    const w = parseTimesOfOperation('Monday to Saturday from 10am to 8pm Sunday from 2pm to 8pm');
    expect(w).toEqual([
      { days: [1, 2, 3, 4, 5, 6], startMin: 600, endMin: 1200 },
      { days: [0], startMin: 840, endMin: 1200 },
    ]);
  });

  it('parses Hounslow Gunnersbury Estate canonical multi-window schedule', () => {
    const w = parseTimesOfOperation('Mon-Fri 09:30-11:30, 15:30-17:30');
    expect(w).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 570, endMin: 690 },
      { days: [1, 2, 3, 4, 5], startMin: 930, endMin: 1050 },
    ]);
  });

  it('parses "at all times", "12noon", shared-meridian ranges, and dot-time canonical hours', () => {
    expect(parseTimesOfOperation('Mon-Sun at all times')).toEqual([
      { days: [0, 1, 2, 3, 4, 5, 6], startMin: 0, endMin: 1440 },
    ]);
    expect(parseTimesOfOperation('Monday to Friday, 10 am to 12noon')).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 600, endMin: 720 },
    ]);
    expect(parseTimesOfOperation('Monday to Friday: 2 - 4pm')).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 840, endMin: 960 },
    ]);
    expect(parseTimesOfOperation('Mon-Fri 10:30-11:30')).toEqual([
      { days: [1, 2, 3, 4, 5], startMin: 630, endMin: 690 },
    ]);
  });
});

describe('evaluateSpot', () => {
  const noHolidays = new Map<string, string>();

  it('marks paid-for bay as PAID during weekday daytime', () => {
    const res = evaluateSpot(baseBay, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('paid');
  });

  it('flips paid-for bay to FREE after 18:30 on weekday evening', () => {
    const res = evaluateSpot(baseBay, { start: new Date('2026-01-06T18:30:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('free');
    expect(res.freeUntil).toBeDefined();
  });

  it('flips Richmond Zone KB street to FREE after noon on weekdays', () => {
    const kewStreet: ParkingSpot = {
      id: 'richmond-st-1',
      source: 'richmond',
      category: 'street-zone',
      name: 'Sandycombe Road',
      subtitle: 'Richmond CPZ KB - South Kew',
      lat: 51.474,
      lon: -0.287,
      restrictionRaw: 'cpz-controlled',
      cpz: 'KB',
      timesOfOperation: 'Monday - Friday 10am - noon',
      bankHolidayFree: true,
    };

    // Tuesday 10:30 -> controlled
    const morning = evaluateSpot(kewStreet, { start: new Date('2026-01-06T10:30:00Z'), durationMins: 60 }, noHolidays);
    expect(morning.status).toBe('restricted');

    // Tuesday 12:00 -> FREE!
    const afternoon = evaluateSpot(kewStreet, { start: new Date('2026-01-06T12:00:00Z'), durationMins: 120 }, noHolidays);
    expect(afternoon.status).toBe('free');

    // Boxing Day Bank Holiday 10:30 -> FREE because bankHolidayFree = true!
    const holidays = new Map([['2026-12-28', 'Boxing Day (substitute day)']]);
    const bh = evaluateSpot(kewStreet, { start: new Date('2026-12-28T10:30:00Z'), durationMins: 60 }, holidays);
    expect(bh.status).toBe('free');
    expect(bh.badge).toBe('Free (Bank Hol)');
  });

  it('marks uncontrolled residential street as FREE all day', () => {
    const freeStreet: ParkingSpot = {
      id: 'richmond-free-1',
      source: 'richmond',
      category: 'street-zone',
      name: 'Petersham Road',
      subtitle: 'Uncontrolled Residential Street',
      lat: 51.45,
      lon: -0.305,
      restrictionRaw: 'free-uncontrolled-street',
      timesOfOperation: '',
    };
    const res = evaluateSpot(freeStreet, { start: new Date('2026-01-06T11:00:00Z'), durationMins: 240 }, noHolidays);
    expect(res.status).toBe('free');
    expect(res.badge).toBe('Free Street');
  });

  it('flips resident permit bay to FREE on Sunday', () => {
    const permitBay: ParkingSpot = {
      ...baseBay,
      id: 'camden-permit',
      restrictionRaw: 'resident permit holders only',
      subtitle: 'Resident Permit Bay',
    };
    const res = evaluateSpot(permitBay, { start: new Date('2026-01-11T11:00:00Z'), durationMins: 180 }, noHolidays);
    expect(res.status).toBe('free');
  });

  it('flags permit bay as RESTRICTED if stay overlaps control start', () => {
    const permitBay: ParkingSpot = {
      ...baseBay,
      id: 'camden-permit',
      restrictionRaw: 'resident permit holders only',
      subtitle: 'Resident Permit Bay',
    };
    const res = evaluateSpot(permitBay, { start: new Date('2026-01-06T07:30:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('restricted');
    expect(res.freeUntil).toBeDefined();
  });

  it('overrides everything when bay is suspended', () => {
    const suspendedBay: ParkingSpot = { ...baseBay, suspended: true };
    const res = evaluateSpot(suspendedBay, { start: new Date('2026-01-11T12:00:00Z'), durationMins: 60 }, noHolidays);
    expect(res.status).toBe('suspended');
  });

  it('evaluates Ealing Zone GP Gunnersbury Park restrictions accurately across windows', () => {
    const gpStreet: ParkingSpot = {
      id: 'ealing-gp-1',
      source: 'ealing',
      category: 'street-zone',
      name: "Pope's Lane",
      subtitle: 'Ealing Zone GP Gunnersbury Park',
      lat: 51.497,
      lon: -0.29,
      restrictionRaw: 'cpz-controlled',
      cpz: 'EA-GP',
      timesOfOperation: 'Monday to Friday from 9am to 10am and 2pm to 3pm.',
      bankHolidayFree: true,
    };

    // Tuesday 09:15 for 1h -> RESTRICTED
    expect(evaluateSpot(gpStreet, { start: new Date('2026-01-06T09:15:00Z'), durationMins: 60 }, noHolidays).status).toBe('restricted');
    // Tuesday 11:00 for 2h -> FREE (until 14:00)
    const midday = evaluateSpot(gpStreet, { start: new Date('2026-01-06T11:00:00Z'), durationMins: 120 }, noHolidays);
    expect(midday.status).toBe('free');
    expect(midday.freeUntil).toBeDefined();
    // Tuesday 14:15 for 1h -> RESTRICTED
    expect(evaluateSpot(gpStreet, { start: new Date('2026-01-06T14:15:00Z'), durationMins: 60 }, noHolidays).status).toBe('restricted');
    // Saturday 09:30 for 2h -> FREE
    expect(evaluateSpot(gpStreet, { start: new Date('2026-01-10T09:30:00Z'), durationMins: 120 }, noHolidays).status).toBe('free');

    // Zone F typo schedule is NOT active on Saturday 15:30
    const zoneFStreet: ParkingSpot = {
      ...gpStreet,
      id: 'ealing-f-1',
      cpz: 'EA-F',
      timesOfOperation: 'Monday to Friday from 9am to10am, 3pm to 4pm and 6pm to 7pm',
    };
    expect(evaluateSpot(zoneFStreet, { start: new Date('2026-01-10T15:30:00Z'), durationMins: 60 }, noHolidays).status).toBe('free');
  });

  it('keeps Blue Badge and EV bays distinct even outside hours', () => {
    const disabledBay: ParkingSpot = { ...baseBay, restrictionRaw: 'disabled (blue badge)' };
    const evBay: ParkingSpot = { ...baseBay, restrictionRaw: 'electric vehicle recharging' };
    const sunday = { start: new Date('2026-01-11T20:00:00Z'), durationMins: 60 };
    expect(evaluateSpot(disabledBay, sunday, noHolidays).status).toBe('disabled');
    expect(evaluateSpot(evBay, sunday, noHolidays).status).toBe('ev');
  });

  it('refines freeUntil boundary to exact 14:00 (not 14:14) and labels street-zone free as Free (Zone Guide)', () => {
    const gpStreet: ParkingSpot = {
      id: 'ealing-gp-2',
      source: 'ealing',
      category: 'street-zone',
      name: 'Almond Avenue',
      subtitle: 'Ealing Zone GP Gunnersbury Park',
      lat: 51.501,
      lon: -0.292,
      restrictionRaw: 'cpz-controlled',
      cpz: 'EA-GP',
      timesOfOperation: 'Monday to Friday from 9am to 10am and 2pm to 3pm.',
      bankHolidayFree: true,
    };

    const res = evaluateSpot(gpStreet, { start: new Date('2026-01-06T10:59:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('free');
    expect(res.badge).toBe('Free (Zone Guide)');
    expect(res.freeUntil?.toISOString()).toBe('2026-01-06T14:00:00.000Z');
    expect(res.detail).toContain('today at 14:00');
  });

  it('catches mid-stay restriction start between 15-minute ticks', () => {
    const gpStreet: ParkingSpot = {
      id: 'ealing-gp-3',
      source: 'ealing',
      category: 'street-zone',
      name: 'Olive Road',
      subtitle: 'Ealing Zone GP Gunnersbury Park',
      lat: 51.5,
      lon: -0.291,
      restrictionRaw: 'cpz-controlled',
      cpz: 'EA-GP',
      timesOfOperation: 'Monday to Friday from 9am to 10am and 2pm to 3pm.',
    };
    // 12:05 + 120m ends at 14:05, overlapping the 14:00 control start
    const res = evaluateSpot(gpStreet, { start: new Date('2026-01-06T12:05:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('restricted');
    expect(res.freeUntil?.toISOString()).toBe('2026-01-06T14:00:00.000Z');
  });

  it('evaluates D-TRO No Waiting, No Stopping, and Limited Waiting rules', () => {
    const noWait: ParkingSpot = {
      id: 'dtro-nw-1',
      source: 'dft-dtro',
      category: 'on-street',
      name: 'East Reach',
      subtitle: 'No Waiting',
      lat: 51.015,
      lon: -3.097,
      restrictionRaw: 'No Waiting (D-TRO)',
      timesOfOperation: 'Daily 09:00-20:00',
    };
    const activeNw = evaluateSpot(noWait, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 60 }, noHolidays);
    expect(activeNw.status).toBe('restricted');
    expect(activeNw.badge).toBe('No Waiting');
    const freeNw = evaluateSpot(noWait, { start: new Date('2026-01-06T21:00:00Z'), durationMins: 60 }, noHolidays);
    expect(freeNw.status).toBe('free');
    expect(freeNw.badge).toBe('Free Now');

    const noStop: ParkingSpot = { ...noWait, id: 'dtro-ns-1', restrictionRaw: 'No Stopping (D-TRO)' };
    expect(evaluateSpot(noStop, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 60 }, noHolidays).badge).toBe('No Stopping');

    const limWait: ParkingSpot = {
      id: 'dtro-lw-1',
      source: 'dft-dtro',
      category: 'on-street',
      name: 'North Street',
      subtitle: 'Limited Waiting',
      lat: 51.016,
      lon: -3.099,
      restrictionRaw: 'Limited Waiting',
      timesOfOperation: 'Mon-Fri 08:00-18:00',
      maximumStay: '2 hours (no return 1 hour)',
    };
    const within = evaluateSpot(limWait, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 90 }, noHolidays);
    expect(within.status).toBe('free');
    expect(within.badge).toBe('Free (Max 2h)');

    const over = evaluateSpot(limWait, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 180 }, noHolidays);
    expect(over.status).toBe('restricted');
    expect(over.badge).toBe('Limited Stay');
  });
});
