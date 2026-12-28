# UK Parking — Street-by-Street Free Parking & Car Park Finder

A fast, zero-backend, zero-token, mobile-first Progressive Web App (PWA) inspired by AppyParking+, powered by **public UK council, TfL, GOV.UK, and OpenStreetMap data**.

## Features

- **Street-by-Street Free On-Street Parking Across All 33 Greater London Authorities (32 Boroughs + City of London — 49,610 streets/bays + 847 CPZ polygons):**
  - **On-Demand Chunked Loading (`public/data/areas/`):** Only downloads the tiny 1–2 borough chunks covering your current viewport (~50–250 KB gzipped), keeping mobile startup & panning instant.
  - **Google Maps-Style `"Search this area"` Button:** Pan freely without mid-drag stutter or network spam; tap **"Search this area"** (or search any destination) to load street-by-street parking for that viewport.
  - **All 33 Covered Authorities:** Barking & Dagenham, Barnet, Bexley, Brent, Bromley, Camden (HD Kerbside bays + live bay suspensions), City of London, Croydon, Ealing (all 63 CPZ zones + Gunnersbury Park Car Park), Enfield, Greenwich, Hackney, Hammersmith & Fulham, Haringey, Harrow, Havering, Hillingdon (plus 28 council car parks), Hounslow (official 2026 Consolidation Order CPZs), Islington, Kensington & Chelsea (RBKC), Kingston upon Thames, Lambeth, Lewisham, Merton, Newham, Redbridge, Richmond upon Thames (plus 25 council car parks), Southwark, Sutton, Tower Hamlets, Waltham Forest, Wandsworth, and Westminster — plus **58 TfL Station Car Parks** and UK-wide OpenStreetMap car parks & EV chargers.
- **Google Maps-Style POI, Landmark & Postcode Search:**
  - Powered by **Photon (OpenStreetMap)** + **Postcodes.io** (zero API keys / zero tokens) — search parks (`Gunnersbury Park`, `Kew Gardens`, `Greenwich Park`), stations, streets, shops, or postcodes with a destination pin on the map.
- **Time Slider & Instant Free/Paid Colour Coding:**
  - Scrub arrival day (`Today`–`+6 days`), arrival time (`00:00`–`23:45` UK time), and stay duration (`30m`–`Overnight`).
  - Automatic **GOV.UK Bank Holiday** free-exemption handling (noting boroughs that enforce on bank holidays such as Hackney, Southwark, and Havering) + live `Free / Paid / Restr.` counts.
- **Mobile Parking Timer & Find My Car:**
  - Saved car pin on the map, live ticking countdown persisted in `localStorage`, auto-suggested *"Until restriction starts"* preset, **1-tap Phone Alert (`.ics`)** calendar reminder download, and **Walk to Car** directions.

## Local Development

```bash
npm install
npm run dev
npm test
npm run build
```

To rebuild all 33 Greater London authority chunks from Geofabrik + live council sources:

```bash
python3 scripts/build-london-chunks.py
python3 scripts/build-ealing-hounslow.py
python3 scripts/build-remaining-london.py
```

## Installing on Mobile (PWA)

Open **https://ryxn167-a11y.github.io/uk-parking/** on your phone:
- **iPhone (Safari):** Tap **Share** → **Add to Home Screen**
- **Android (Chrome):** Tap **⋮** → **Install app**

> **Disclaimer:** Data is compiled from public council, TfL, GOV.UK, and OpenStreetMap sources. Always check physical street signs, corner yellow lines, and temporary suspension boards before leaving your vehicle.
