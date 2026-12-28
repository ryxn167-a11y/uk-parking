import fs from 'node:fs/promises';
import path from 'node:path';

const OVERPASS_ENDPOINTS = [
  'https://overpass.private.coffee/api/interpreter',
  'https://overpass.kumi.systems/api/interpreter',
];

const CPZ_CACHE_PATH = path.resolve('scripts/.richmond-cpz-cache.json');
const OSM_CACHE_PATH = path.resolve('scripts/.osm-streets-cache.json');

function normStreet(name) {
  return name
    .toUpperCase()
    .replace(/['’.,]/g, '')
    .replace(/\bSAINT\b/g, 'ST')
    .replace(/\s+/g, ' ')
    .trim();
}

function titleCase(str) {
  return str
    .toLowerCase()
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .replace(/\bSt\b/g, 'St');
}

function simplifyCoords(coords) {
  if (coords.length <= 4) {
    return coords.map(([lon, lat]) => [Number(lon.toFixed(5)), Number(lat.toFixed(5))]);
  }
  const out = [];
  for (let i = 0; i < coords.length; i++) {
    if (i === 0 || i === coords.length - 1 || i % 2 === 0) {
      out.push([Number(coords[i][0].toFixed(5)), Number(coords[i][1].toFixed(5))]);
    }
  }
  return out;
}

function pointInRing(lon, lat, ring) {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const xi = ring[i][0];
    const yi = ring[i][1];
    const xj = ring[j][0];
    const yj = ring[j][1];
    const intersect = yi > lat !== yj > lat && lon < ((xj - xi) * (lat - yi)) / (yj - yi + 1e-12) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

function pointInGeometry(lon, lat, geom) {
  if (!geom) return false;
  if (geom.type === 'Polygon') {
    if (!pointInRing(lon, lat, geom.coordinates[0])) return false;
    for (let i = 1; i < geom.coordinates.length; i++) {
      if (pointInRing(lon, lat, geom.coordinates[i])) return false;
    }
    return true;
  }
  if (geom.type === 'MultiPolygon') {
    for (const poly of geom.coordinates) {
      if (pointInRing(lon, lat, poly[0])) {
        let inHole = false;
        for (let i = 1; i < poly.length; i++) {
          if (pointInRing(lon, lat, poly[i])) {
            inHole = true;
            break;
          }
        }
        if (!inHole) return true;
      }
    }
  }
  return false;
}

async function fetchOverpass(query) {
  let lastErr;
  for (let round = 0; round < 3; round++) {
    for (const endpoint of OVERPASS_ENDPOINTS) {
      try {
        const res = await fetch(endpoint, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/x-www-form-urlencoded;charset=UTF-8',
            'User-Agent': 'uk-parking-builder/1.0',
          },
          body: `data=${encodeURIComponent(query)}`,
          signal: AbortSignal.timeout(28000),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return await res.json();
      } catch (err) {
        lastErr = err;
        await new Promise((r) => setTimeout(r, 2000));
      }
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
  throw lastErr;
}

async function loadOrFetchOsmStreets() {
  let osmCache = {};
  try {
    osmCache = JSON.parse(await fs.readFile(OSM_CACHE_PATH, 'utf8'));
  } catch {}

  const tiles = [
    { key: 'rich_core_w', box: [51.452, -0.340, 51.486, -0.295], label: 'Richmond Town / St Margarets / Twickenham' },
    { key: 'rich_core_e', box: [51.452, -0.295, 51.488, -0.232], label: 'Kew / North Sheen / East Sheen / Barnes' },
    { key: 'rich_south', box: [51.422, -0.345, 51.452, -0.280], label: 'South Twickenham / Teddington / Petersham' },
    { key: 'hf_south', box: [51.466, -0.252, 51.495, -0.184], label: 'Hammersmith & Fulham South' },
    { key: 'hf_north', box: [51.495, -0.252, 51.516, -0.184], label: 'Hammersmith & Fulham North' },
  ];

  for (const t of tiles) {
    if (Array.isArray(osmCache[t.key]) && osmCache[t.key].length > 0) {
      console.log(`  Using cached OSM streets for ${t.label} (${osmCache[t.key].length} ways).`);
      continue;
    }
    const [s, w, n, e] = t.box;
    console.log(`  Fetching OSM streets for ${t.label}...`);
    const q = `[out:json][timeout:22];(
      way["highway"~"^(residential|unclassified|living_street|tertiary)$"]["name"]["access"!="private"]["access"!="no"](${s},${w},${n},${e});
    );out geom;`;
    try {
      const data = await fetchOverpass(q);
      const ways = (data.elements ?? [])
        .filter((el) => el.type === 'way' && el.tags?.name && Array.isArray(el.geometry) && el.geometry.length >= 2)
        .map((el) => ({ id: el.id, name: el.tags.name, geometry: el.geometry }));
      osmCache[t.key] = ways;
      await fs.writeFile(OSM_CACHE_PATH, JSON.stringify(osmCache));
      console.log(`    -> Cached ${ways.length} ways.`);
    } catch (err) {
      console.warn(`    -> Failed (${err.message}), skipping tile.`);
    }
    await new Promise((r) => setTimeout(r, 1500));
  }

  const dedupe = (keys) => {
    const m = new Map();
    for (const k of keys) {
      for (const w of osmCache[k] ?? []) m.set(w.id, w);
    }
    return Array.from(m.values());
  };

  return {
    richmondWays: dedupe(['rich_core_w', 'rich_core_e', 'rich_south']),
    hfWays: dedupe(['hf_south', 'hf_north']),
  };
}

async function fetchRichmondUsrnList() {
  const html = await (await fetch('https://www.richmond.gov.uk/services/parking/cpz/cpz_times')).text();
  const options = [...html.matchAll(/<option value="(\d+)">([^<]+)<\/option>/g)];
  const byName = new Map();
  for (const [, usrn, rawLabel] of options) {
    const cleanLabel = rawLabel.replace(/&amp;/g, '&').trim();
    const [streetPart, ...rest] = cleanLabel.split(',');
    const key = normStreet(streetPart);
    if (!key) continue;
    if (!byName.has(key)) byName.set(key, []);
    byName.get(key).push({
      usrn,
      label: cleanLabel,
      town: rest.join(',').trim(),
    });
  }
  console.log(`  Loaded ${options.length} official Richmond USRN entries (${byName.size} unique street names).`);
  return byName;
}

async function lookupUsrnCpz(usrn) {
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const h1 = await (
        await fetch(
          `https://www.richmond.gov.uk/services/parking/cpz/cpz_times?postcode=&property=&USRN=${usrn}&findproperty=Search`,
          { signal: AbortSignal.timeout(14000) }
        )
      ).text();

      let h2 = h1;
      const uprnMatch = h1.match(/id="UPRN"[\s\S]{0,600}?<option value="(\d{6,})"/i);
      if (uprnMatch) {
        h2 = await (
          await fetch(
            `https://www.richmond.gov.uk/services/parking/cpz/cpz_times?UPRN=${uprnMatch[1]}&propertyidentified=Select`,
            { signal: AbortSignal.timeout(14000) }
          )
        ).text();
      }

      const parkMatch = h2.match(/<h2[^>]*>\s*Parking\s*<\/h2>([\s\S]{0,1800}?)(?:<h2|<\/section>)/i);
      if (!parkMatch) continue;

      const text = parkMatch[1]
        .replace(/<[^>]+>/g, ' ')
        .replace(/&amp;/g, '&')
        .replace(/\s+/g, ' ')
        .trim();

      const cpzMatch = text.match(
        /Controlled Parking Zone\s*\(CPZ\)\s*:\s*([A-Z0-9]+)\s*[-–]\s*(.+?)(?=\s+Times\s*:|\s+This property|$)/i
      );
      const timesMatch = text.match(/Times\s*:\s*([\s\S]+?)(?=This property|View|Resident|Pay|$)/i);

      if (cpzMatch) {
        const code = cpzMatch[1].trim().toUpperCase();
        const zoneName = cpzMatch[2].trim();
        const rawTimes = timesMatch ? timesMatch[1].trim() : '';
        const lowerTimes = rawTimes.toLowerCase();
        const bankHolidayFree =
          lowerTimes.includes('bank and public holidays free') ||
          lowerTimes.includes('bank and public holidays are free') ||
          lowerTimes.includes('bank holidays free') ||
          lowerTimes.includes('bank holidays are free');
        return {
          inCpz: true,
          code,
          zoneName,
          times: rawTimes.replace(/\s+/g, ' ').trim(),
          bankHolidayFree,
        };
      }

      if (
        /not in a controlled parking zone|not part of a controlled parking zone|not eligible for parking permits/i.test(
          text
        )
      ) {
        return { inCpz: false };
      }

      if (/parking/i.test(text) && !/controlled parking zone/i.test(text)) {
        return { inCpz: false };
      }
    } catch {
      await new Promise((r) => setTimeout(r, 350));
    }
  }
  return null;
}

async function fetchRichmondCarParks() {
  const url =
    'https://gis.richmond.gov.uk/mapserver?map=LBRGeo1_geojson_WGS&SERVICE=WFS&VERSION=1.1.0&REQUEST=GetFeature&typename=Car_Park&outputformat=geojson&SRSNAME=EPSG:4326';
  const json = await (await fetch(url)).json();
  const parks = [];
  for (const f of json.features ?? []) {
    const p = f.properties ?? {};
    const coords = f.geometry?.coordinates;
    const lat = Number(p.Northing) || (Array.isArray(coords) ? coords[1] : NaN);
    const lon = Number(p.Easting) || (Array.isArray(coords) ? coords[0] : NaN);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;

    parks.push({
      id: `richmond-cp-${p.MapMarkerId || p.OBJECTID}`,
      source: 'richmond',
      category: 'car-park',
      name: (p.Title || 'Richmond Car Park').trim(),
      subtitle: [p.Address1, p.Town].filter(Boolean).join(', ') || 'Richmond Council Car Park',
      lat: Number(lat.toFixed(5)),
      lon: Number(lon.toFixed(5)),
      restrictionRaw: 'richmond off-street car park',
      timesOfOperation: 'Check entrance board (many free evenings & Sundays)',
      postcode: (p.Postcode || '').trim() || undefined,
      fee: 'yes',
      tariff: 'London Borough of Richmond upon Thames Council Car Park (RingGo / Pay & Display).',
    });
  }
  console.log(`  Loaded ${parks.length} official Richmond Council car parks.`);
  return parks;
}

async function fetchHfCpzs() {
  try {
    const url =
      'https://opendata.arcgis.com/api/v3/datasets/c15c9a3aca054d4cb7c6b3f84779d64d_10/downloads/data?format=geojson&spatialRefId=4326';
    const json = await (await fetch(url)).json();
    const zones = [];
    for (const f of json.features ?? []) {
      const p = f.properties ?? {};
      const geom = f.geometry;
      if (!geom || (geom.type !== 'Polygon' && geom.type !== 'MultiPolygon')) continue;
      const code = String(p.ZONE || p.CPZ || p.Zone || p.OBJECTID_12 || 'HF').trim();
      const days = String(p.DAYS || '').trim();
      const time = String(p.TIME_ || p.TIMES || '').trim();
      const schedule = [days, time].filter(Boolean).join(' ');
      zones.push({
        id: `hf-cpz-${p.OBJECTID_12 || code}`,
        code: `HF-${code}`,
        name: `Hammersmith & Fulham Zone ${code}`,
        weekdayHours: schedule || 'Check street sign',
        saturdayHours: '',
        timesOfOperation: schedule,
        geometry: geom,
      });
    }
    console.log(`  Loaded ${zones.length} Hammersmith & Fulham CPZ polygons.`);
    return zones;
  } catch (err) {
    console.warn('  H&F CPZ fetch failed:', err.message);
    return [];
  }
}

async function main() {
  const maxBatch = parseInt(process.env.RICHMOND_BATCH || '260', 10);
  console.log(`Building street-by-street dataset (max ${maxBatch} new Richmond lookups this run)...`);

  let cpzCache = {};
  try {
    cpzCache = JSON.parse(await fs.readFile(CPZ_CACHE_PATH, 'utf8'));
    console.log(`  Loaded ${Object.keys(cpzCache).length} cached Richmond CPZ lookups.`);
  } catch {}

  const [usrnByName, carParks, hfCpzs] = await Promise.all([
    fetchRichmondUsrnList(),
    fetchRichmondCarParks(),
    fetchHfCpzs(),
  ]);

  const { richmondWays, hfWays } = await loadOrFetchOsmStreets();

  // Match Richmond OSM streets to official Richmond USRN list
  const matchedRichmond = new Map();
  for (const way of richmondWays) {
    const key = normStreet(way.name);
    const usrnMatches = usrnByName.get(key);
    if (!usrnMatches || usrnMatches.length === 0) continue;
    if (!matchedRichmond.has(key)) {
      const midPt = way.geometry[Math.floor(way.geometry.length / 2)];
      // Distance squared from Richmond Town / Kew / Sheen heart (51.464, -0.298)
      const dist2 = (midPt.lat - 51.464) ** 2 + (midPt.lon - -0.298) ** 2;
      matchedRichmond.set(key, {
        key,
        name: way.name,
        usrnEntry: usrnMatches[0],
        dist2,
        ways: [],
      });
    }
    matchedRichmond.get(key).ways.push(way);
  }

  const sortedRichmond = Array.from(matchedRichmond.values()).sort((a, b) => a.dist2 - b.dist2);
  const toLookup = sortedRichmond.filter((s) => !(s.key in cpzCache)).slice(0, maxBatch);
  console.log(
    `Matched ${sortedRichmond.length} Richmond streets; checking ${toLookup.length} uncached core streets (concurrency=8)...`
  );

  let idx = 0;
  let done = 0;
  const workers = Array.from({ length: 8 }, async () => {
    while (idx < toLookup.length) {
      const st = toLookup[idx++];
      const res = await lookupUsrnCpz(st.usrnEntry.usrn);
      if (res) cpzCache[st.key] = res;
      done++;
      if (done % 25 === 0 || done === toLookup.length) {
        await fs.writeFile(CPZ_CACHE_PATH, JSON.stringify(cpzCache));
        console.log(`  Checked & saved ${done}/${toLookup.length} (total cached: ${Object.keys(cpzCache).length})...`);
      }
    }
  });
  await Promise.all(workers);

  const streets = [];
  let richFree = 0;
  let richCpz = 0;

  for (const st of sortedRichmond) {
    const cpz = cpzCache[st.key];
    if (!cpz) continue;

    const lines = st.ways.map((w) => simplifyCoords(w.geometry.map((pt) => [pt.lon, pt.lat])));
    const firstLine = lines[0];
    const mid = firstLine[Math.floor(firstLine.length / 2)];
    const lineGeometry =
      lines.length === 1
        ? { type: 'LineString', coordinates: lines[0] }
        : { type: 'MultiLineString', coordinates: lines };
    const townNote = st.usrnEntry.town ? ` · ${titleCase(st.usrnEntry.town)}` : '';

    if (cpz.inCpz) {
      richCpz++;
      streets.push({
        id: `richmond-st-${st.usrnEntry.usrn}`,
        source: 'richmond',
        category: 'street-zone',
        name: st.name,
        subtitle: `Richmond CPZ ${cpz.code} (${cpz.zoneName})${townNote}`,
        lat: mid[1],
        lon: mid[0],
        lineGeometry,
        restrictionRaw: 'cpz-controlled',
        timesOfOperation: cpz.times || 'Monday to Saturday 8.30am to 6.30pm',
        cpz: cpz.code,
        bankHolidayFree: cpz.bankHolidayFree,
      });
    } else {
      richFree++;
      streets.push({
        id: `richmond-st-${st.usrnEntry.usrn}`,
        source: 'richmond',
        category: 'street-zone',
        name: st.name,
        subtitle: `Uncontrolled Residential Street${townNote}`,
        lat: mid[1],
        lon: mid[0],
        lineGeometry,
        restrictionRaw: 'free-uncontrolled-street',
        timesOfOperation: '',
      });
    }
  }

  // Classify Hammersmith & Fulham residential streets against official H&F CPZ polygons
  const hfByName = new Map();
  for (const way of hfWays) {
    const midPt = way.geometry[Math.floor(way.geometry.length / 2)];
    const zone = hfCpzs.find((z) => pointInGeometry(midPt.lon, midPt.lat, z.geometry));
    if (!zone) continue;
    const key = `${normStreet(way.name)}:${zone.code}`;
    if (!hfByName.has(key)) {
      hfByName.set(key, { name: way.name, zone, ways: [] });
    }
    hfByName.get(key).ways.push(way);
  }

  let hfStreetCount = 0;
  for (const [, entry] of hfByName) {
    const lines = entry.ways.map((w) => simplifyCoords(w.geometry.map((pt) => [pt.lon, pt.lat])));
    const firstLine = lines[0];
    const mid = firstLine[Math.floor(firstLine.length / 2)];
    const lineGeometry =
      lines.length === 1
        ? { type: 'LineString', coordinates: lines[0] }
        : { type: 'MultiLineString', coordinates: lines };
    hfStreetCount++;
    streets.push({
      id: `hf-st-${hfStreetCount}`,
      source: 'richmond',
      category: 'street-zone',
      name: entry.name,
      subtitle: `${entry.zone.name} · Hammersmith & Fulham`,
      lat: mid[1],
      lon: mid[0],
      lineGeometry,
      restrictionRaw: 'cpz-controlled',
      timesOfOperation: entry.zone.timesOfOperation || 'Monday to Friday 9.00am to 5.00pm',
      cpz: entry.zone.code,
      bankHolidayFree: true,
    });
  }

  const outPath = path.resolve('public/data/richmond-data.json');
  await fs.mkdir(path.dirname(outPath), { recursive: true });
  await fs.writeFile(
    outPath,
    JSON.stringify({
      generatedAt: new Date().toISOString(),
      streets,
      carParks,
      hfCpzs,
    })
  );

  const stat = await fs.stat(outPath);
  console.log(
    `DONE! Saved ${outPath} (${(stat.size / 1024).toFixed(1)} KB): ${richFree + richCpz} Richmond streets (${richFree} free all-day, ${richCpz} CPZ) + ${hfStreetCount} H&F CPZ streets, ${carParks.length} Richmond car parks, ${hfCpzs.length} H&F CPZs.`
  );
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
