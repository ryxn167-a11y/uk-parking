import { describe, expect, it } from 'vitest';
import {
  buildGoogleMapsLinks,
  estimateWalk,
  haversineMeters,
  snapPointToGeometry,
} from './navigation';
import type { GeoLineGeometry } from '../types';

describe('navigation utilities', () => {
  it('computes haversine distance and walking estimate accurately', () => {
    // ~250 m apart near Gunnersbury Park
    const a = { lat: 51.497, lon: -0.29 };
    const b = { lat: 51.49925, lon: -0.29 };
    const dist = haversineMeters(a, b);
    expect(dist).toBeGreaterThan(240);
    expect(dist).toBeLessThan(260);

    const walk = estimateWalk(a, b);
    expect(walk.walkMins).toBe(4);
    expect(walk.distanceLabel).toBe('310 m');
    expect(walk.summary).toBe('~4 min walk (310 m)');
  });

  it('snaps a clicked point onto the nearest segment of a street LineString', () => {
    const street: GeoLineGeometry = {
      type: 'LineString',
      coordinates: [
        [-0.29, 51.495],
        [-0.29, 51.501],
      ],
    };
    const snapped = snapPointToGeometry(
      { lat: 51.5002, lon: -0.2898 },
      street,
      { lat: 51.498, lon: -0.29 }
    );
    expect(snapped.lon).toBeCloseTo(-0.29, 5);
    expect(snapped.lat).toBeCloseTo(51.5002, 4);
  });

  it('falls back to spot coordinates when geometry or click is absent', () => {
    const snapped = snapPointToGeometry(null, undefined, { lat: 51.4741234, lon: -0.2876543 });
    expect(snapped).toEqual({ lat: 51.474123, lon: -0.287654 });
  });

  it('builds Google Maps pin, Android Auto driving URLs, and share text', () => {
    const links = buildGoogleMapsLinks({
      lat: 51.4971234,
      lon: -0.2904567,
      name: "Pope's Lane",
      subtitle: 'Uncontrolled Residential Street · Ealing',
      statusBadge: 'Free Street',
      destinationLabel: 'Gunnersbury Park',
      walkSummary: '~3 min walk (240 m)',
    });

    expect(links.openPinUrl).toBe(
      'https://www.google.com/maps/search/?api=1&query=51.497123%2C-0.290457'
    );
    expect(links.driveUrl).toBe(
      'https://www.google.com/maps/dir/?api=1&destination=51.497123%2C-0.290457&travelmode=driving&dir_action=navigate'
    );
    expect(links.streetViewUrl).toBe(
      'https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=51.497123,-0.290457'
    );
    expect(links.shareTitle).toBe("Pope's Lane (Free Street)");
    expect(links.shareText).toContain("Pope's Lane");
    expect(links.shareText).toContain('~3 min walk (240 m) to Gunnersbury Park');
  });
});
