# UK Parking — Street-by-Street Free Parking & Car Park Finder

A fast, zero-backend, zero-token, mobile-first Progressive Web App (PWA) inspired by AppyParking+, powered by **public UK council, TfL, GOV.UK, and OpenStreetMap data**.

## Features

- **Street-by-Street Free On-Street Parking Across 77 UK Highway Authorities (303,896 streets/bays · 1,121 CPZ/RPZ polygons · 240 tiled chunks):**
  - **On-Demand Spatially Tiled Loading (`public/data/areas/`):** Only downloads the tiny 1–2 authority tiles covering your current viewport (~80–250 KB gzipped), keeping mobile startup & panning instant across the entire UK.
  - **Google Maps-Style `"Search this area"` Button:** Pan freely without mid-drag stutter or network spam; tap **"Search this area"** (or search any UK destination) to load street-by-street parking for that viewport.
  - **All 33 Greater London Authorities (32 Boroughs + City of London):** Barking & Dagenham, Barnet, Bexley, Brent, Bromley, Camden (HD Kerbside + live bay suspensions), City of London, Croydon, Ealing, Enfield, Greenwich, Hackney, Hammersmith & Fulham, Haringey, Harrow, Havering, Hillingdon (+ 28 council car parks), Hounslow, Islington, Kensington & Chelsea, Kingston upon Thames, Lambeth, Lewisham, Merton, Newham, Redbridge, Richmond upon Thames (+ 25 council car parks), Southwark, Sutton, Tower Hamlets, Waltham Forest, Wandsworth, and Westminster.
  - **44 Major UK Counties & Cities Across England & Wales:** Portsmouth, Hampshire, Surrey (all 10 districts), Kent, Southend-on-Sea, Thurrock, Hertfordshire, Buckinghamshire, Oxfordshire, Wokingham, Bristol (+ 20 RPZ polygons & 51 council car parks), Bournemouth/Christchurch/Poole (BCP), Devon, Plymouth, Somerset, Swindon, Gloucestershire, Leicester, Leicestershire, Warwickshire, Northamptonshire, Herefordshire, Stoke-on-Trent, Sandwell, Manchester, Bolton, Sefton, Cheshire East, Halton, Lancashire, Cumberland, Leeds, Bradford, Calderdale, York, East Riding, Hull, Newcastle upon Tyne, Sunderland, Stockton-on-Tees, Cardiff, Newport, Caerphilly, and Pembrokeshire.
  - **Honest UK-Wide Fallback:** Areas outside the 77 covered authorities display a clear notice banner (*"Street CPZ rules not added for this area yet — showing car parks & EV only"*) and automatically load live OpenStreetMap car parks & EV chargers.
- **Driving & Android Auto Handoff (Google Maps):**
  - Tap the exact end of any street closest to your destination — snaps the pin directly to your tapped point, displays **estimated walking time & distance** to your searched destination, and offers 1-tap **Open in Maps** (saves straight to Google Maps Recents for Android Auto), **Drive Now** (turn-by-turn navigation), and native **Share Pin**.
- **Google Maps-Style POI, Landmark & Postcode Search:**
  - Powered by **Photon (OpenStreetMap)** + **Postcodes.io** (zero API keys / zero tokens) — search parks, stations, towns (`Portsmouth`, `Bristol`, `Manchester`, `Cardiff`), streets, or postcodes with a destination pin on the map.
- **Time Slider & Instant Free/Paid Colour Coding:**
  - Scrub arrival day (`Today`–`+6 days`), arrival time (`00:00`–`23:45` UK time), and stay duration (`30m`–`Overnight`).
  - Automatic **GOV.UK Bank Holiday** free-exemption handling + live `Free / Paid / Restr.` counts.
- **Mobile Parking Timer & Find My Car:**
  - Saved car pin on the map, live ticking countdown persisted in `localStorage`, auto-suggested *"Until restriction starts"* preset, **1-tap Phone Alert (`.ics`)** calendar reminder download, and **Walk to Car** directions.

## Local Development

```bash
npm install
npm run dev
npm test
npm run build
```

To rebuild all 77 UK highway authority chunks from Geofabrik + live council sources:

```bash
python3 scripts/build-london-chunks.py
python3 scripts/build-ealing-hounslow.py
python3 scripts/build-remaining-london.py
python3 scripts/build-uk-pack.py
```

## Installing on Mobile (PWA)

Open **https://ryxn167-a11y.github.io/uk-parking/** on your phone:
- **iPhone (Safari):** Tap **Share** → **Add to Home Screen**
- **Android (Chrome):** Tap **⋮** → **Install app**

> **Disclaimer:** Data is compiled from public council, TfL, GOV.UK, and OpenStreetMap sources. Always check physical street signs, corner yellow lines, and temporary suspension boards before leaving your vehicle.
