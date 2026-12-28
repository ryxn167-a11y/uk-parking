# UK Parking — Time-Aware Kerbside & Car Park Finder

A zero-backend, zero-token, mobile-first Progressive Web App (PWA) inspired by AppyParking+, powered entirely by **free, publicly available UK government, council, TfL, and OpenStreetMap data**.

## Features (v1)

- **Time Slider & Instant Free/Paid Colour Coding:** Scrub arrival day (`Today` to +6 days), arrival time (`00:00`–`23:45` in 15-minute steps, UK `Europe/London` time), and stay duration (`30m`–`Overnight`). Kerbside bays recolour locally at 60fps:
  - **Green** — Free for your entire stay (including permit & paid bays outside controlled hours)
  - **Amber** — Paid / pay-by-phone during your stay
  - **Red** — Permit holders only, loading, restricted, or **live bay suspension**
  - **Blue** — Blue Badge / disabled bay
  - **Teal** — EV charging bay
- **London HD Kerbside + UK-Wide Coverage:**
  - **London Borough of Camden** official kerbside bay geometries (`7hiv-3r9k`), **53 Controlled Parking Zone (CPZ) polygons** (`vf6e-iymu`), and **live bay suspensions** (`av3b-8trg`)
  - **TfL Station Car Parks** (`58` Greater London locations)
  - **UK-wide OpenStreetMap** off-street car parks & EV chargers via Overpass
  - **UK Postcode & Place Search** via Postcodes.io + GPS "Locate Me"
  - **UK Bank Holiday Awareness** via GOV.UK Bank Holidays API
- **Mobile Parking Timer & Find My Car:**
  - Drops a saved car pin on the map with live ticking countdown persisted in `localStorage`
  - Auto-suggests **"Until restriction starts"** when parking in a free-until bay
  - **1-tap Phone Calendar Alert (`.ics`)** download with a 15-minute prior reminder so lock-screen alerts fire reliably on iOS and Android
  - **Walk Back to Car** directions link & copyable RingGo/PayByPhone location codes

## Tech Stack

- **Vite + TypeScript** (strict mode, lightweight modular architecture)
- **MapLibre GL JS** + **OpenStreetMap** raster basemap
- **Vanilla CSS** mobile-first design system
- **Vitest** unit tests for the UK schedule parser & restriction engine
- **Offline-first London snapshot** (`public/data/london-snapshot.json`) refreshed via `scripts/refresh-snapshot.mjs` + GitHub Actions

## Local Development

```bash
npm install
npm run dev
```

Run tests and production build:

```bash
npm test
npm run build
```

Refresh the bundled London open-data snapshot manually:

```bash
node scripts/refresh-snapshot.mjs
```

## Installing on Mobile (PWA)

Once deployed on GitHub Pages:
- **iPhone (Safari):** Open the site → tap **Share** → **Add to Home Screen**.
- **Android (Chrome):** Open the site → tap **Menu (⋮)** → **Install app** / **Add to Home screen**.

> **Disclaimer:** Data is sourced from public council, TfL, GOV.UK, and OpenStreetMap feeds. Always check physical street signage and temporary yellow suspension boards before leaving your vehicle.
