import fs from 'node:fs/promises';
import path from 'node:path';

async function fetchJson(url) {
  const res = await fetch(url, {
    headers: { 'User-Agent': 'uk-parking-snapshot/1.0 (github.com/ryxn167-a11y/uk-parking)' },
  });
  if (!res.ok) throw new Error(`${url} -> HTTP ${res.status}`);
  return res.json();
}

function titleCase(str) {
  return str
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .replace(/\bEv\b/g, 'EV');
}

function mapCategory(raw) {
  const r = raw.toLowerCase();
  if (r.includes('disabled') || r.includes('blue badge')) return 'disabled';
  if (r.includes('electric') || r.includes('ev ')) return 'ev';
  if (r.includes('motorcycle')) return 'motorcycle';
  if (r.includes('loading')) return 'loading';
  return 'on-street';
}

function safeParseLine(raw) {
  if (!raw) return undefined;
  try {
    const parsed = JSON.parse(raw);
    if (parsed && (parsed.type === 'LineString' || parsed.type === 'MultiLineString')) return parsed;
  } catch {}
  return undefined;
}

async function main() {
  console.log('Fetching live UK public parking snapshot (Camden + TfL + GOV.UK Bank Holidays)...');

  // 1. Bank Holidays
  const bhRaw = await fetchJson('https://www.gov.uk/bank-holidays.json');
  const bankHolidays = (bhRaw['england-and-wales']?.events ?? []).map((e) => [e.date, e.title]);

  // 2. Camden Suspensions (Active Suspended)
  const suspParams = new URLSearchParams({
    $where: "suspension_status = 'Suspended'",
    $select: 'space_identifier,suspension_status,road_name,controlled_parking_zone,location_point,last_uploaded',
    $limit: '500',
  });
  const suspRows = await fetchJson(`https://opendata.camden.gov.uk/resource/av3b-8trg.json?${suspParams}`);
  const suspendedBayIds = new Set();
  const suspensions = [];
  const seenSusp = new Set();
  for (const row of suspRows) {
    const sid = row.space_identifier ?? '';
    const bayPrefix = sid.length > 3 ? sid.slice(0, -3) : sid;
    if (bayPrefix) suspendedBayIds.add(bayPrefix);
    const coords = row.location_point?.coordinates;
    if (!coords || coords.length < 2) continue;
    const key = bayPrefix || sid;
    if (seenSusp.has(key)) continue;
    seenSusp.add(key);
    suspensions.push({
      id: `camden-susp-${key}`,
      source: 'camden',
      category: 'suspended',
      name: row.road_name ? titleCase(row.road_name) : 'Suspended Bay',
      subtitle: 'Active Parking Suspension',
      lat: coords[1],
      lon: coords[0],
      restrictionRaw: 'suspended',
      timesOfOperation: 'at any time',
      cpz: row.controlled_parking_zone,
      suspended: true,
      suspensionNote: 'Reported as Suspended in Camden live suspensions feed.',
      lastUpdated: row.last_uploaded,
    });
  }

  // 3. Camden Kerbside Bays across Central Camden / Fitzrovia / Euston / Bloomsbury / King's Cross / Camden Town
  const bayParams = new URLSearchParams({
    $where: 'within_box(location, 51.545, -0.155, 51.515, -0.112)',
    $select: [
      'unique_identifier',
      'restriction_type',
      'parking_spaces',
      'times_of_operation',
      'maximum_stay',
      'tariff',
      'cashless_identifier',
      'road_name',
      'postcode',
      'controlled_parking_zone',
      'latitude',
      'longitude',
      'epsg_4326_geojson_geometry',
      'last_uploaded',
    ].join(','),
    $limit: '1600',
  });
  const bayRows = await fetchJson(`https://opendata.camden.gov.uk/resource/7hiv-3r9k.json?${bayParams}`);
  const camdenBays = [];
  for (const r of bayRows) {
    const uid = r.unique_identifier;
    const lat = Number(r.latitude);
    const lon = Number(r.longitude);
    if (!uid || !Number.isFinite(lat) || !Number.isFinite(lon)) continue;
    const restrictionRaw = (r.restriction_type || 'permit holders only').trim();
    const suspended = suspendedBayIds.has(uid);
    const spaces = r.parking_spaces ? parseInt(r.parking_spaces, 10) : undefined;
    camdenBays.push({
      id: `camden-${uid}`,
      source: 'camden',
      category: suspended ? 'suspended' : mapCategory(restrictionRaw),
      name: r.road_name ? titleCase(r.road_name) : 'Camden Kerbside Bay',
      subtitle: titleCase(restrictionRaw),
      lat,
      lon,
      lineGeometry: safeParseLine(r.epsg_4326_geojson_geometry),
      spaces: Number.isFinite(spaces) ? spaces : undefined,
      restrictionRaw,
      timesOfOperation: (r.times_of_operation || '').trim(),
      maximumStay: r.maximum_stay && r.maximum_stay !== 'N/A' ? r.maximum_stay : undefined,
      tariff: r.tariff && r.tariff !== 'N/A' ? r.tariff : undefined,
      cashlessCode: r.cashless_identifier && r.cashless_identifier !== 'N/A' ? r.cashless_identifier : undefined,
      cpz: r.controlled_parking_zone,
      postcode: r.postcode,
      suspended,
      suspensionNote: suspended ? 'This bay has an active Camden suspension today.' : undefined,
      lastUpdated: r.last_uploaded,
    });
  }

  // 4. Camden CPZ Polygons (all 53)
  const cpzParams = new URLSearchParams({
    $select: 'identifier,controlled_parking_zone_code,controlled_parking_zone_name,control_monday_to_friday,control_saturday,location',
    $limit: '100',
  });
  const cpzRows = await fetchJson(`https://opendata.camden.gov.uk/resource/vf6e-iymu.json?${cpzParams}`);
  const cpzZones = [];
  for (const r of cpzRows) {
    const geom = r.location;
    if (!geom || typeof geom !== 'object' || (geom.type !== 'Polygon' && geom.type !== 'MultiPolygon')) continue;
    const weekday = (r.control_monday_to_friday || '').trim();
    const sat = (r.control_saturday || '').trim();
    const parts = [];
    if (weekday && weekday.toLowerCase() !== 'none' && weekday.toLowerCase() !== 'n/a') parts.push(`mon-fri ${weekday}`);
    if (sat && sat.toLowerCase() !== 'none' && sat.toLowerCase() !== 'n/a') parts.push(`sat ${sat}`);
    cpzZones.push({
      id: `cpz-${r.identifier || r.controlled_parking_zone_code}`,
      code: r.controlled_parking_zone_code || 'CPZ',
      name: r.controlled_parking_zone_name || r.controlled_parking_zone_code || 'Controlled Zone',
      weekdayHours: weekday || 'N/A',
      saturdayHours: sat || 'None',
      timesOfOperation: parts.join(', '),
      geometry: geom,
    });
  }

  // 5. TfL Station Car Parks (all 58)
  const tflRaw = await fetchJson('https://api.tfl.gov.uk/Place/Type/CarPark');
  const tflCarParks = tflRaw
    .filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon))
    .map((p) => {
      const props = new Map((p.additionalProperties ?? []).map((x) => [x.key, x.value]));
      const spaces = props.get('NumberOfSpaces') ? parseInt(props.get('NumberOfSpaces'), 10) : undefined;
      const payCode = props.get('SmartParkingLocationCode');
      const addr1 = props.get('Address1');
      return {
        id: `tfl-${p.id}`,
        source: 'tfl',
        category: 'car-park',
        name: p.commonName,
        subtitle: addr1 ? `TfL Station Car Park · ${addr1}` : 'TfL Station Car Park',
        lat: p.lat,
        lon: p.lon,
        spaces: Number.isFinite(spaces) ? spaces : undefined,
        restrictionRaw: 'tfl off-street car park',
        timesOfOperation: props.get('OpeningHours') || 'Daily',
        cashlessCode: payCode && payCode !== '0' ? payCode : undefined,
        postcode: props.get('PostCode') || undefined,
        fee: 'yes',
        tariff: 'TfL / Saba station car park tariff (check signage or RingGo/PayByPhone).',
      };
    });

  const snapshot = {
    generatedAt: new Date().toISOString(),
    bankHolidays,
    camdenBays,
    cpzZones,
    suspensions,
    tflCarParks,
  };

  const outPath = path.resolve('public/data/london-snapshot.json');
  await fs.mkdir(path.dirname(outPath), { recursive: true });
  await fs.writeFile(outPath, JSON.stringify(snapshot));
  const stat = await fs.stat(outPath);
  console.log(
    `Saved ${outPath} (${(stat.size / 1024).toFixed(1)} KB): ${camdenBays.length} Camden bays, ${cpzZones.length} CPZs, ${suspensions.length} suspensions, ${tflCarParks.length} TfL car parks, ${bankHolidays.length} bank holidays.`
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
