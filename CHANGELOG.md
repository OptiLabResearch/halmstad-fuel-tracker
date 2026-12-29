# Changelog

## 2026-12-29 — Fuel Log Photo OCR (Optional)
- Added optional multimodal Vision OCR (`backend/app/receipt_ocr.py`, zero new Python dependencies) supporting 1–2 photos of Swedish fuel pump displays, receipts, app screenshots, and car dashboard odometers.
- Uses **Gemini Flash-Lite** (`gemini-3.5-flash-lite`, with automatic fallback to `gemini-3.1-flash-lite` on transient 429/503/timeout) or any OpenAI-compatible HTTPS vision endpoint; strictly disabled unless `GEMINI_API_KEY` / `FUEL_OCR_API_KEY` (or `FUEL_OCR_BASE_URL`) is configured.
- Added `GET /api/fuel-log/ocr-status` and rate-limited `POST /api/fuel-log/scan-images` with magic-byte validation, in-memory processing (no disk/DB photo storage), Swedish number/fuel normalization, math reconciliation, and odometer-vs-trip-meter sanity warnings.
- Added **Scan photo(s)** UI bar in Quick Log Fill-up with client-side canvas resizing (max 1600px JPEG, strips GPS/EXIF after extracting capture timestamp as fallback date), thumbnail previews, 2nd-photo merge mode, autofill highlights, and warning banner (`styles.css` / `app.js` / `index.html` `?v=13`).
- Added unit tests in `backend/tests/test_receipt_ocr.py`.

## 2026-12-29 — Open-Source Distribution Preparation
- Prepared repository for public self-hosted GitHub release: added MIT `LICENSE`, `THIRD_PARTY_NOTICES.md`, documented `.env.example`, and multi-arch (`linux/amd64`, `linux/arm64`) GitHub Actions GHCR publish workflow (`.github/workflows/docker-publish.yml`).
- Hardened `Dockerfile` (OCI labels, `PYTHONPATH=/app/backend`, non-root `uid 1000`) and created clean, portable `docker-compose.yml` (personal host overrides separated into gitignored `docker-compose.override.yml`).
- Made Google Places search circles (`build_search_circles`), `bensinstation.nu` city (`FUEL_BENSINSTATION_CITY`), and `FUEL_GOOGLE_STORE_HISTORY` (default `false` for Google Maps Platform Terms compliance) configurable via environment variables.
- Removed personal host paths, private URLs, and personal placeholder strings across docs, frontend, and `market_events.json`; moved personal Infisical deploy script to gitignored `scripts/deploy.local.sh`.
- Made `test_manual_report_savings_and_alerts` independent of container `FUEL_ORIGIN_*` env vars.

## 2026-12-29 — My Vehicle Tab & Offline Vehicle Catalog
- Bundled validated offline CC BY 4.0 vehicle specification catalog (`backend/data/vehicles_catalog.csv.gz`, 479 KB, 44 Swedish/EU passenger-car makes, **26,335** variants from `cardata.wiki`) with outlier scrubbing (80 bad tank values, 29 combined, 29 urban, 19 extra-urban, 46 duplicates removed) and strict separation from saved user profiles.
- Added `backend/app/vehicles.py` (catalog loader/validator, optional HTTPS-allowlisted `cardata.wiki` refresher, personalized SEK/mil/range/annual/benchmark math, and detour break-even calculator distinguishing **additional round-trip detour km** from total distance).
- Added `vehicle_catalog` and `user_vehicles` SQLite tables, `/api/vehicles/*` & `/api/my-vehicles/*` REST endpoints, `sync-vehicles` CLI command, and enriched `/api/savings` items with `detour` metrics.
- Built **My Vehicle** tab with quick search & cascading Make → Model → Year → Fuel → Variant picker, manual vehicle creation/editing, multiple saved vehicles & comparison table, live interactive sliders/inputs (annual km, consumption, price, tank, fuel level, desired refill), honest weekday timing & EU WOB/local savings insights, collapsible specs with provenance badges & `Reset to catalog`, and standalone **"Is It Worth the Detour?"** calculator.
- Upgraded **Savings** table and **Station Detail Drawer** with explicit extra round-trip detour km, gross vs net savings, and break-even distance.
- Added `backend/tests/test_vehicles.py` unit & API integration tests.
- Added client-side Swedish license plate quick lookup (`car.info` & `biluppgifter.se`, opening in a new tab with strict `ABC123` / `ABC12A` validation — no scraping or API keys).
- Fixed mobile navigation menu (replaced broken horizontal-scroll tab strip caused by `flex-wrap: nowrap` with a compact single-row header + hamburger dropdown panel including city search) and eliminated horizontal page overflow across all views and narrow breakpoints (`styles.css` / `index.html` `?v=11`).
- Added **"Use my current location"** GPS button inside the location picker (desktop & mobile) with reverse geocoding via rate-limited/cached `GET /api/location/reverse` (`styles.css` / `app.js` / `index.html` `?v=12`).

## 2026-12-29 — History Tab v2 (Benchmarks, Events, Tax Wedge & Seasonality)
- Added stdlib-only historical collectors (`backend/app/providers/benchmark_history.py`) for `fuel-prices.eu` D1 (EU Weekly Oil Bulletin SE avg + tax wedge, CC BY 4.0, 2005+), OKQ8 Företag daily `.xlsx` (2007+, all 5 fuels + gross/net VAT), daily Brent crude, and USD/SEK FX (Frankfurter + Riksbanken).
- Added strictly separated `benchmark_history`, `benchmark_sync_state`, and `macro_history` SQLite tables plus cross-source typo suppression (flags transient single-source spikes such as OKQ8 `2007-08-12`).
- Added pure-Python `backend/app/history_analytics.py` (multi-window anomaly detector, curated event matcher with macro context, period changes, complete-week Friedman weekday stats with honest impact badges, and trend-neutral monthly seasonality).
- Seeded `backend/data/market_events.json` with 20 curated global & Swedish tax/`reduktionsplikt` events (2005–2026) and shaded policy bands.
- Upgraded `/api/history/dashboard`, added `/api/history/sync`, extended `/api/history` max `days` to `10950`, and added `sync-benchmarks` CLI command.
- Rebuilt History tab UI with KPI strip, `30D/90D/1Y/3Y/5Y/ALL` Chart.js + `chartjs-plugin-annotation` chart, event category filters & detail drawer, `My Fill-ups` overlay, `Tax Wedge` breakdown toggle, Weekday Timing, Monthly Seasonality, and Period Changes table.
- Added unit test suite `backend/tests/test_history_benchmarks.py`.

## 2026-12-28 — Initial Production Build & Real Data Launch
- **Phase 1 API validation:** Benchmarked Google Places API (New), HERE Fuel Prices API v3, TomTom Search/Orbis/Fuel Prices API, `bensinstation.nu`, `bensinpriser.nu`, `drivmedelspriser.se`, and chain websites.
- **Backend & deployment:** Built FastAPI + SQLite (WAL) + modular provider adapters + Arcane-compliant Docker Compose + Tailscale Serve route `/fuel/` (`127.0.0.1:8792`).
- **UI redesign:** English-first, `d2.webp`-inspired emerald minimalist design with light/dark mode, crisp Leaflet price-marker pills, fixed map z-index, clickable sortable headers, SVG favicon, and PWA manifest.
- **Discounts & memberships:** Verified and seeded 16 rules (Preem `1.00 kr/l` Christmas campaign through 2026-12-31, Circle K EXTRA tiers `0.15 / 0.20 / 0.25 kr/l`, OKQ8 annual cashback, CarPay/Tanka, INGO free litres, St1/Qstar editable rules) with `Europe/Stockholm` expiration and daily source-URL checks.
- **TomTom discovery fix:** Enabled `categorySet=7311` station discovery (46 returned, 37 matched to Google/HERE), stopped unauthorized `fuelPrice.json` calls, and clarified entitlement status.
- **Fuel Log & Driving Analytics:** Implemented `fill_ups` table, 2-of-3 pump solver, LubeLogger-style partial/missed-fill math, `L/10km` units, inline Edit + `Pending` badge, CSV import/export, receipt paste parser, price-vs-market chart, and loaded 30 real receipts (Dec 2025 – Dec 2026).
- **Travel & polish:** Added searchable on-demand Sweden location picker (Nominatim + keyboard nav), route corridor lookup (`Halmstad → Trollhättan`), OSRM road distances, webhook test alerts, DB backup download, `Cache-Control: no-cache` on `/static/`, startup fetch quota guard, and 2 new MCP Fuel Log tools (10 total).
