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
});

describe('evaluateSpot', () => {
  const noHolidays = new Map<string, string>();

  it('marks paid-for bay as PAID during weekday daytime', () => {
    // Tuesday 2026-01-06 10:00 UTC (GMT = London local)
    const res = evaluateSpot(baseBay, { start: new Date('2026-01-06T10:00:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('paid');
  });

  it('flips paid-for bay to FREE after 18:30 on weekday evening', () => {
    // Tuesday 2026-01-06 18:30 UTC for 2 hours
    const res = evaluateSpot(baseBay, { start: new Date('2026-01-06T18:30:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('free');
    expect(res.freeUntil).toBeDefined();
  });

  it('flips resident permit bay to FREE on Sunday', () => {
    const permitBay: ParkingSpot = {
      ...baseBay,
      id: 'camden-permit',
      restrictionRaw: 'resident permit holders only',
      subtitle: 'Resident Permit Bay',
    };
    // Sunday 2026-01-11 11:00 UTC for 3 hours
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
    // Tuesday 07:30 for 2 hours -> overlaps 08:30 start!
    const res = evaluateSpot(permitBay, { start: new Date('2026-01-06T07:30:00Z'), durationMins: 120 }, noHolidays);
    expect(res.status).toBe('restricted');
    expect(res.freeUntil).toBeDefined();
  });

  it('overrides everything when bay is suspended', () => {
    const suspendedBay: ParkingSpot = { ...baseBay, suspended: true };
    const res = evaluateSpot(suspendedBay, { start: new Date('2026-01-11T12:00:00Z'), durationMins: 60 }, noHolidays);
    expect(res.status).toBe('suspended');
  });

  it('surfaces UK Bank Holiday advisory note', () => {
    const holidays = new Map([['2026-12-28', 'Boxing Day (substitute day)']]);
    const res = evaluateSpot(baseBay, { start: new Date('2026-12-28T11:00:00Z'), durationMins: 60 }, holidays);
    expect(res.isBankHoliday).toBe(true);
    expect(res.bankHolidayName).toContain('Boxing Day');
    expect(res.detail).toContain('Bank Holiday');
  });

  it('keeps Blue Badge and EV bays distinct even outside hours', () => {
    const disabledBay: ParkingSpot = { ...baseBay, restrictionRaw: 'disabled (blue badge)' };
    const evBay: ParkingSpot = { ...baseBay, restrictionRaw: 'electric vehicle recharging' };
    const sunday = { start: new Date('2026-01-11T20:00:00Z'), durationMins: 60 };
    expect(evaluateSpot(disabledBay, sunday, noHolidays).status).toBe('disabled');
    expect(evaluateSpot(evBay, sunday, noHolidays).status).toBe('ev');
  });
});
