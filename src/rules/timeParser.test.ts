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

  it('keeps Blue Badge and EV bays distinct even outside hours', () => {
    const disabledBay: ParkingSpot = { ...baseBay, restrictionRaw: 'disabled (blue badge)' };
    const evBay: ParkingSpot = { ...baseBay, restrictionRaw: 'electric vehicle recharging' };
    const sunday = { start: new Date('2026-01-11T20:00:00Z'), durationMins: 60 };
    expect(evaluateSpot(disabledBay, sunday, noHolidays).status).toBe('disabled');
    expect(evaluateSpot(evBay, sunday, noHolidays).status).toBe('ev');
  });
});
