# UK Parking — Street-by-Street Free Parking & Car Park Finder

A fast, zero-backend, zero-token, mobile-first Progressive Web App (PWA) inspired by AppyParking+, powered by **public UK council, TfL, GOV.UK, and OpenStreetMap data**.

## Features

- **Street-by-Street Free On-Street Parking Across 18 Greater London Boroughs (23,361 streets/bays + 528 CPZ polygons):**
  - **On-Demand Chunked Loading (`public/data/areas/`):** Only downloads the tiny 1–2 borough chunks covering your current viewport (~50–200 KB gzipped), keeping mobile startup & panning instant.
  - **Google Maps-Style `"Search this area"` Button:** Pan freely without mid-drag stutter or network spam; tap **"Search this area"** (or search any destination) to load street-by-street parking for that viewport.
  - **Covered Boroughs:** Ealing (all 63 CPZ zones + Gunnersbury Park Car Park), Hounslow (official 2026 Consolidation Order CPZs), Richmond upon Thames, Camden (HD kerbside bays + live bay suspensions), Hammersmith & Fulham, Kensington & Chelsea (RBKC), Kingston upon Thames, Merton, Lambeth, Barnet, Haringey, Harrow, Newham, Barking & Dagenham, Tower Hamlets, Islington, City of London, and Westminster — plus **58 TfL Station Car Parks**, **25 Richmond Council Car Parks**, and UK-wide OpenStreetMap car parks & EV chargers.
- **Google Maps-Style POI, Landmark & Postcode Search:**
  - Powered by **Photon (OpenStreetMap)** + **Postcodes.io** (zero API keys / zero tokens) — search parks (`Gunnersbury Park`, `Kew Gardens`), stations, streets, shops, or postcodes with a destination pin on the map.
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

To rebuild all 18 Greater London borough chunks from Geofabrik + live council sources:

```bash
python3 scripts/build-london-chunks.py
python3 scripts/build-ealing-hounslow.py
```

## Installing on Mobile (PWA)

Open **https://ryxn167-a11y.github.io/uk-parking/** on your phone:
- **iPhone (Safari):** Tap **Share** → **Add to Home Screen**
- **Android (Chrome):** Tap **⋮** → **Install app**

> **Disclaimer:** Data is compiled from public council, TfL, GOV.UK, and OpenStreetMap sources. Always check physical street signs, corner yellow lines, and temporary suspension boards before leaving your vehicle.
