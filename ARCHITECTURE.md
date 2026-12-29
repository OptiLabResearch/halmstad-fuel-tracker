# Architecture — TankKoll Halmstad

## Overview
Single-container Python **FastAPI + SQLite (WAL) + vanilla ES frontend** deployed with Docker Compose on `127.0.0.1:8792`, routed privately through Tailscale Serve at `/fuel/`.

```text
Tailscale Serve (/fuel/) -> FastAPI (8792) -> SQLite WAL (data/fuel_tracker.db)
                               |
          +--------------------+--------------------+
          |                    |                    |
 Google Places (New)   bensinstation.nu    HERE Fuel v3 (optional)
(primary live, 4h)     (list prices, 6h)   (PAID, FUEL_HERE_ENABLED=false)
          |
   TomTom Search (24h, station discovery only; Fuel Prices API = HTTP 403)
   OSRM public router (cached road distances + route corridor midpoints)
   OSM Nominatim (free on-demand Swedish city search)
```

## SQLite Tables (`backend/app/db.py`)
- `stations` — canonical deduplicated stations (`google_place_id`, `here_id`, `tomtom_id`, `is_favourite`)
- `current_prices` — latest price per `(station_id, fuel_type, provider)` with `is_suspect` sanity flag
- `price_history` — timestamped price history (HERE, Google, bensinstation.nu, manual reports)
- `chain_prices` — recommended list prices from `bensinstation.nu`
- `api_usage` & `provider_state` — daily/monthly call counts, latency, last error, hard caps
- `alerts` & `alert_events` — price-drop thresholds + webhook delivery
- `discount_rules` & `discount_checks` — declarative rules + daily source-URL change checks
- `road_distances` — cached OSRM road km & drive duration per `(origin_key, station_id)`
- `fill_ups` — personal fuel log entries (linked to `station_id`, partial/missed fill flags)
- `benchmark_history` & `benchmark_sync_state` — strictly separated national benchmarks (`eu_wob_d1` CC BY 4.0 weekly consumer avg + tax wedge; `okq8_b2b` daily B2B list prices)
- `macro_history` — daily Brent crude (USD/bbl) & USD/SEK FX context for event/anomaly tooltips
- `vehicle_catalog` — offline CC BY 4.0 vehicle specification catalog (`cardata.wiki`, 44 Swedish/EU makes, 26,335 validated variants bundled in `backend/data/vehicles_catalog.csv.gz`)
- `user_vehicles` — saved personal vehicle profiles, manual overrides, ownership valuation (`ownership_type`, `purchase_date`, `purchase_price_sek`, `estimated_value_sek`, `current_odometer_km`), and active driving settings (strictly decoupled from `vehicle_catalog` reloads)
- `expense_categories` — built-in 15 Swedish vehicle cost categories (`fixed`, `variable`, `financing`) + custom user categories
- `expenses` — single source of truth for all ownership expenses with unique `(source_type, source_id)` and `(recurring_rule_id, recurring_period_key)` constraints to guarantee zero double-counting across Fuel Log, Maintenance, Insurance, and Recurring rules
- `recurring_expense_rules` & `expense_budgets` — scheduled recurring expenses and monthly/annual spending budgets
- `maintenance_records` & `maintenance_tasks` — workshop/DIY/parts/tyre/inspection records (synced to `expenses`) and date/mileage interval definitions
- `insurance_policies` — active and historical insurance policies (auto-creates renewal reminders)
- `reminders` — centralized vehicle reminders (insurance renewal, tax, inspection, maintenance, tyre changes, budget alerts, custom)
- `app_settings` — origin, tank size (`60 L`), consumption, webhook URL, `discount_profile`

## Ownership Costs & Receipt Storage (`ownership.py`, `ownership_db.py`, `ownership_api.py`)
- Monetary aggregations use `Decimal` rounding (`ROUND_HALF_UP`).
- Economic ownership cost separates **actual cash expenses**, **fixed vs. variable costs**, **financing & leasing**, and **depreciation** (never combining purchase price, loan principal, and depreciation; leased vehicles report `0` depreciation).
- Receipt attachments (JPEG/PNG/WebP/PDF, verified by magic bytes, max 8 MB) live in `/app/data/receipts/` under UUID filenames and are served with `Content-Disposition: attachment` and `X-Content-Type-Options: nosniff`.
- `/api/backup/full.zip` exports both a consistent SQLite online backup and `/app/data/receipts/`.
- `backend/data/insurance_benchmarks.json` stores sourced, publicly published Swedish insurance averages (Compricer, Hedvig, Zmarta) with zero invented pricing coefficients.

## Nationwide Swedish Fuel Price Coverage (`sweden_geo.py`, `sweden_coverage.py`, `sweden_api.py`)
- **Open station directory:** ~3,415 Swedish `amenity=fuel` stations imported from OpenStreetMap Overpass (ODbL) into `se_stations`, mapped offline via pure-Python ray-casting point-in-polygon against bundled SCB/OKFSE GeoJSON (`swedish_regions.geojson`: 21 counties, `swedish_municipalities.geojson`: 290 municipalities).
- **6-tier honest price resolution:** `reported`, `last_known`, `estimated` (only when `>= 3` recent `<= 48h` observations from `>= 2` distinct stations), `chain_reference`, `national_reference` (EU WOB), `unavailable`.
- **Budget & feature flag guard:** HERE Fuel Prices v3 is a **paid service** gated by `FUEL_HERE_ENABLED` (default `false`). When disabled, `HereFuelProvider.is_configured()` is `false`, `fetch()`/`fetch_bbox()` short-circuit before any HTTP call, scheduler polling/startup/manual refresh/remote lookup/corridor/Sweden refresh/CLI/MCP paths skip HERE, and HERE-specific UI controls are hidden. Previously collected HERE rows remain intact and attributed. To reactivate without code changes, set `FUEL_HERE_ENABLED=true`, inject `HERE_API`, and restart. When enabled, on-demand HERE `bbox` queries (max 400 km × 400 km, `limit=2500`, `countryCode=SWE` filter) use TTL deduplication (`se_refresh_log`) and hard daily + monthly caps; the scheduled 9-tile Sweden daily sweep (`270 calls/mo`) defaults to **OFF**.

## Core Engines
1. **Station Matching (`matcher.py`):** Exact provider ID match first, then brand + proximity (`<= 180 m`) / address match. Active DB cropped to `<= 25 km` from Halmstad center.
2. **Discount Engine (`discounts.py`):** Evaluates active memberships, cards, `Europe/Stockholm` campaign dates, rolling 90-day Circle K tiers (`0.15 / 0.20 / 0.25 kr/l`), welcome fills, INGO free litres, Tanka redeemable bonus, and separate OKQ8 annual cashback (never double-counted with CarPay).
3. **Fuel Log Engine (`fuel_log.py`):** 2-of-3 solver (`litres`, `effective_price_sek`, `total_paid_sek`), consecutive full-tank interval consumption (`L/100 km` & `L/10km`), carry-forward across partial fills and odometer-less fills, `missed_previous` reset, volume-weighted average price, `SEK/mil`, and anomaly detection.
4. **MCP Server (`mcp_server.py`):** 10 low-token stdio tools talking to `http://127.0.0.1:8792`.
