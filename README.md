# TankKoll

Self-hosted Swedish fuel price tracker, 20-year historical benchmark explorer, personal Fuel Log, vehicle cost dashboard, REST API, CLI, and MCP server — built with **FastAPI**, **SQLite (WAL)**, and a **zero-build responsive SPA**.

Works **out of the box with zero API keys** using free, open datasets. Add optional API keys (HERE, Google Places, TomTom) whenever you want live station-level pump prices near any city in Sweden.

> **License:** [MIT](LICENSE) for source code · Third-party dataset attributions in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Features

- **Live Station Map & Overview**
  - Interactive Leaflet map with color-coded price pills (light & dark mode, responsive mobile drawer menu).
  - Multi-provider matching & deduplication across **Google Places API (New)** (primary live pump prices), **TomTom Search** (discovery), **bensinstation.nu** (recommended chain list prices), and optional **HERE Fuel Prices API v3** (paid service, disabled by default via `FUEL_HERE_ENABLED=false`).
  - Searchable Sweden city picker (rate-limited Nominatim) + one-tap **Use my current location** (browser GPS + reverse geocoding over HTTPS).
  - Cached **OSRM** road distances and route corridor lookups.
- **My Vehicle & Detour Calculator**
  - Bundled offline **26,335-variant** European/Swedish vehicle specification catalog (`cardata.wiki`, CC BY 4.0, 479 KB gzipped — no external API keys required).
  - Quick search, cascading Make → Model → Year → Fuel → Variant picker, manual creation/overrides, and multi-vehicle comparison.
  - Live cost sliders (annual distance, consumption, price, tank size, fuel level, refill amount) in Swedish conventions (`SEK`, `L`, `km`, `kr/l`, `L/10km`).
  - Client-side Swedish license plate quick lookup (`car.info` & `biluppgifter.se`, opens in a new tab — no scraping).
  - **"Is It Worth the Detour?"** calculator distinguishing **extra round-trip detour distance** from total station distance, showing gross/net savings and break-even distance.
- **History v2 (20+ Years of Swedish Fuel Context)**
  - Automatic first-boot backfill of **EU Weekly Oil Bulletin** Sweden averages + tax wedge (2005+, CC BY 4.0 via `fuel-prices.eu`), **OKQ8 Företag** daily B2B list prices (2007+, incl./excl. VAT), **Brent crude**, and **USD/SEK** exchange rates (Frankfurter / Riksbanken).
  - 20 curated geopolitical, OPEC, and Swedish tax/`reduktionsplikt` event annotations + automatic multi-window anomaly detection.
  - Fuel vs. tax wedge chart, weekday timing analysis (complete-week Friedman test with honest impact badges), and trend-neutral monthly seasonality.
- **Personal Fuel Log**
  - 2-of-3 pump solver (litres / price / total), partial-fill & missed-fill consumption tracking (`L/10km`, `kr/mil`), receipt paste parser, CSV import/export, and spend/price comparison charts.
- **Discounts & Memberships**
  - Pre-seeded Swedish chain rules (`backend/data/discounts.json`) with `Europe/Stockholm` campaign validity, stacking control, annual cashback separation, and manual campaign editor.
- **Alerts & Reminders**
  - Fuel price threshold, 1-day drop, and multi-day drop alerts with **Telegram Bot** and generic **HTTPS webhook** (ntfy / Discord / JSON) delivery.
  - Centralized vehicle reminders for insurance renewals, vehicle tax, mandatory inspections (`besiktning`), scheduled/mileage-based maintenance, seasonal tyre changes, budget thresholds, and custom tasks.
- **Ownership Costs & Vehicle Management**
  - **Navigation:** Responsive persistent collapsible sidebar (desktop/tablet) and accessible fullscreen overlay menu (mobile, no bottom nav).
  - **Unified Expenses (`expenses` table):** 15 built-in categories + custom categories, recurring rules with duplicate prevention, CSV import/export, local Swedish receipt text parser (user confirmation always required), and safe local receipt attachment storage (`/app/data/receipts/`).
  - **Single Source of Truth:** Fuel Log entries and Service & Maintenance records sync automatically into Expenses via unique source constraints (`source_type`, `source_id`) so expenses are never counted twice.
  - **TCO Dashboard:** Separates actual cash expenses, fixed vs. variable costs, financing/leasing, depreciation (owned vs. leased, loan principal excluded), YoY comparison, budget vs. actual, and cost per km / Swedish **mil** (explicitly labeled as actual odometer vs. estimated annual mileage).
  - **Service & Maintenance:** Workshop, DIY, spare parts, oil/filter, tyre changes, inspections, and date/mileage interval tracking.
  - **Insurance & Benchmarks:** Policy history, cost per km/mil, renewal reminders, free external comparison links (Compricer, Zmarta, Insplanet, Konsumenternas), and a sourced local Swedish insurance benchmark table (no invented pricing coefficients, averages are not quotes).
  - *Note on local OCR:* Heavy server-side OCR engines (e.g. Tesseract/PaddleOCR) are intentionally omitted to stay comfortably within the 256 MB Docker memory budget; use the free local receipt text parser or the optional Vision OCR integration.
- **REST API, CLI & MCP Server**
  - Auto-generated OpenAPI docs at `/api/docs`.
  - CLI (`python -m app.cli --help`) and 10-tool stdio MCP server (`backend/mcp_server.py`).

---

## Quick Start (Docker Compose)

Prerequisites: Docker Engine with Docker Compose v2.

### Option 1: Build from source (recommended for reviewing before publish)

```bash
git clone https://github.com/OptiLabResearch/halmstad-fuel-tracker.git
cd halmstad-fuel-tracker
cp .env.example .env
mkdir -p data
sudo chown 1000:1000 data
# Optional: edit .env to set your city/coordinates and API keys
docker compose up -d --build
```

Open `http://127.0.0.1:8792` in your browser.

### Option 2: Prebuilt multi-arch image (AMD64 & ARM64)

Once GitHub Actions publishes to GitHub Container Registry, edit `docker-compose.yml` to uncomment `image: ghcr.io/optilabresearch/halmstad-fuel-tracker:latest` (or run directly):

```bash
mkdir -p tankkoll/data && chown 1000:1000 tankkoll/data
docker run -d --name tankkoll \
  -p 127.0.0.1:8792:8792 \
  -v "$PWD/tankkoll/data:/app/data" \
  --env-file .env \
  --restart unless-stopped \
  ghcr.io/optilabresearch/halmstad-fuel-tracker:latest
```

### What happens automatically on first boot?
1. Initializes SQLite WAL database at `/app/data/fuel_tracker.db` and runs idempotent schema migrations.
2. Seeds Swedish chain discount rules (`backend/data/discounts.json`).
3. Loads the bundled offline **26,335-variant** vehicle catalog (`backend/data/vehicles_catalog.csv.gz`).
4. Downloads free historical benchmarks (**EU WOB D1**, **OKQ8 Företag**, **Brent crude**, **USD/SEK**) in the background (~15–30 seconds).
5. Polls **bensinstation.nu** chain list prices for `FUEL_BENSINSTATION_CITY`, plus any live station APIs for which you supplied keys.

---

## Configuration

Copy `.env.example` to `.env` and customize as needed. All variables have safe defaults.

| Variable | Default | Description |
| --- | --- | --- |
| `FUEL_BIND_ADDR` | `127.0.0.1` | Host interface to bind (`0.0.0.0` for LAN access — consider `FUEL_ADMIN_TOKEN`). |
| `FUEL_PORT` | `8792` | Host port mapped to container port `8792`. |
| `FUEL_ROOT_PATH` | *(empty)* | Set e.g. `/fuel` when mounted under a reverse-proxy subpath. Configure Uvicorn with the same `UVICORN_ROOT_PATH` when the proxy strips that prefix. |
| `FUEL_ADMIN_TOKEN` | *(empty)* | Optional owner password. When configured, the browser prompts for username `tankkoll` and this password. Automation can use the same value as a bearer token. Use HTTPS for remote access. |
| `FUEL_ALLOWED_ORIGINS` | *(empty)* | Optional comma-separated CORS origins (not needed for same-origin UI). |
| `FUEL_ORIGIN_LABEL` | `Halmstad` | Default home location label. |
| `FUEL_ORIGIN_LAT` / `FUEL_ORIGIN_LON` | `56.6745` / `12.8578` | Default home coordinates. |
| `FUEL_SEARCH_CENTER_LAT` / `FUEL_SEARCH_CENTER_LON` | `56.6745` / `12.8578` | Center coordinates for live station polling. |
| `FUEL_SEARCH_RADIUS_M` | `25000` | Station search radius in meters. |
| `FUEL_BENSINSTATION_CITY` | `Halmstad` | City slug on `bensinstation.nu` (e.g. `Stockholm`, `Goteborg`, `Malmo`, or empty to disable). |
| `FUEL_TANK_SIZE_L` | `60.0` | Default tank size (litres). |
| `FUEL_CONSUMPTION_L_PER_100KM` | `7.5` | Default fuel consumption (L/100 km). |
| `FUEL_HERE_ENABLED` | `false` | Explicit feature flag for HERE Fuel Prices v3 (**paid service**). When `false`, zero HERE requests can occur even if `HERE_API` is set, and HERE-specific UI controls are hidden. |
| `HERE_API` *(or `HERE_API_KEY`)* | *(empty)* | Optional HERE Fuel Prices API v3 key (only used when `FUEL_HERE_ENABLED=true`). |
| `GOOGLE_MAPS_API_KEY` | *(empty)* | Optional Google Places API (New) key. |
| `TOMTOM_API_KEY` | *(empty)* | Optional TomTom Search API key (station discovery only). |
| `FUEL_HERE_MONTHLY_LIMIT` | `500` | Hard monthly local call cap for HERE. |
| `FUEL_GOOGLE_MONTHLY_LIMIT` | `800` | Hard monthly local call cap for Google Places. |
| `FUEL_TOMTOM_MONTHLY_LIMIT` | `200` | Hard monthly local call cap for TomTom. |
| `FUEL_GOOGLE_STORE_HISTORY` | `false` | Keeps Google prices in memory only (6h TTL) by default to respect Google Maps Platform Terms. |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | *(empty)* | Optional Telegram price-drop alert delivery. |
| `GEMINI_API_KEY` *(or `FUEL_OCR_API_KEY`)* | *(empty)* | Optional Vision OCR key for scanning pump/receipt/app/dashboard photos into Fuel Log (disabled by default). |
| `FUEL_OCR_PROVIDER` | `gemini` | OCR backend: `gemini` or `openai` (any OpenAI-compatible HTTPS endpoint). |
| `FUEL_OCR_MODEL` | `gemini-3.5-flash-lite` | Vision model name for photo scanning (`FUEL_OCR_FALLBACK_MODEL` retries on 429/503). |
| `FUEL_OCR_BASE_URL` | *(empty)* | Optional custom HTTPS base URL for OpenAI-compatible vision endpoints. |
| `FUEL_ENABLE_SCHEDULER` | `true` | Enable background polling & benchmark sync. |
| `FUEL_SEED_SAMPLE_DATA` | `false` | Load temporary sample fill-ups on an empty database (removable via UI). |

See [`.env.example`](.env.example) for polling intervals and cooldown settings.

---

## Data Sources & API Requirements

| Source | API Key Needed? | Cost | Notes |
| --- | --- | --- | --- |
| `cardata.wiki` vehicle catalog (bundled) | No | Free | CC BY 4.0 · 26,335 variants, works fully offline. |
| `fuel-prices.eu` D1 (EU WOB SE) | No | Free | CC BY 4.0 · Weekly consumer avg & tax wedge (2005+). |
| OKQ8 Företag daily `.xlsx` | No | Free | Daily B2B list prices incl./excl. VAT (2007+). |
| Brent crude (`datasets/oil-prices`) | No | Free | Daily USD/bbl context series. |
| Frankfurter / Riksbanken SWEA | No | Free | Daily USD/SEK FX rate. |
| `bensinstation.nu` | No | Free | Recommended chain list prices per Swedish city. |
| OpenStreetMap Nominatim & OSRM | No | Free | Geocoding (1 req/s rate limit), reverse GPS & road routing. |
| **Google Places API (New)** | Yes (`GOOGLE_MAPS_API_KEY`) | Freemium | Primary live pump price provider (95/98/E85 coverage). Respects `FUEL_GOOGLE_MONTHLY_LIMIT`. **Review Google Terms** before enabling `FUEL_GOOGLE_STORE_HISTORY`. |
| **HERE Fuel Prices API v3** | Yes (`HERE_API` + `FUEL_HERE_ENABLED=true`) | **Paid service** | Disabled by default to prevent charges. Historical HERE data already stored remains attributed where shown. |
| **TomTom Search API** | Yes (`TOMTOM_API_KEY`) | Freemium | Station discovery only. |
| **Google AI Studio (Gemini Flash)** *(optional)* | Yes (`GEMINI_API_KEY`) | Free tier / low cost | Optional Fuel Log photo OCR (pump, receipt, app screenshot, dashboard). Images are resized client-side and processed in memory only — never saved to disk. Free-tier inputs may be reviewed by Google per their terms. |

Full attribution & license details live in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

---

## Persistent Storage, Updates & Backups

Persistent state consists of the SQLite WAL database at **`./data/fuel_tracker.db`** and receipt files under **`./data/receipts/`**. Keep the data directory and SQLite sidecars writable by the application UID, including after host backup and inspection jobs.

### Backup

Use **Download full backup** in Settings or `GET /api/backup/full.zip`. The archive contains a SQLite snapshot and its referenced receipts. Supply the owner credential when enabled. A DB-only download is available for database maintenance. Keep backups private and encrypted and record the time of the last verified restore.

### CSV exchange

Spreadsheet exports escape cells interpreted as formulas. TankKoll imports reverse that escaping for versioned exports. Use `?dry_run=true` on either import endpoint to review accepted and skipped rows without writing. Map vehicle and station IDs to the destination before importing across instances. Linked maintenance and fuel expenses are skipped by the expense import to avoid doubling source records. Use the full archive for migration, including receipts and linked records. CSV imports accept up to 5,000 rows and 2 MiB per file.

### External services and privacy

Map tiles reveal the displayed area and network address to the tile service. Geocoding and routing send submitted place names or relevant coordinates to Nominatim and OSRM. OCR sends selected images to the configured provider and can incur separate charges. The runtime disables URL access logging. If you add a reverse proxy, omit query strings from its access logs and set a retention period.

### Restore

1. Stop the service and all external database clients.
2. Preserve the existing data directory as a rollback copy, including any WAL and shared-memory files.
3. Unpack a trusted full archive into a fresh data directory. Verify database integrity, referenced receipt files and UID 1000 ownership. Never combine a restored database with old SQLite sidecars.
4. Start the service and check `/api/health/ready`, vehicle and expense totals, and receipt downloads. Rehearse on an isolated instance before replacing live data.

### Updating
```bash
git pull
docker compose up -d --build
# Or if using prebuilt GHCR images:
docker compose pull && docker compose up -d
```
Schema migrations run automatically on startup without overwriting your fill-ups, alerts, discounts, or saved vehicles.

---

## Reverse Proxy & HTTPS

All frontend asset and API requests use **relative paths** (`./static/...`, `./api/...`), so TankKoll runs cleanly at `/` or behind a subpath like `/fuel/` (set both `FUEL_ROOT_PATH=/fuel` and `UVICORN_ROOT_PATH=/fuel` in the container when the proxy strips the prefix).

HTTPS is **required** by browsers for the **Use my current location** GPS button (localhost is also allowed).

Example Caddy snippet for subpath `/fuel/`:
```caddy
handle_path /fuel/* {
    reverse_proxy 127.0.0.1:8792
}
```

---

## CLI & MCP Server

```bash
# CLI help
docker compose exec tankkoll python -m app.cli --help

# Refresh vehicle catalog or historical benchmarks manually
docker compose exec tankkoll python -m app.cli sync-benchmarks
docker compose exec tankkoll python -m app.cli sync-vehicles --remote

# Run the test suite in a disposable container
docker build --target test -t tankkoll:test .
docker run --rm --network none -e FUEL_ENABLE_SCHEDULER=false tankkoll:test
```

### MCP Server (10 stdio tools)
`get_cheapest_fuel`, `get_station_prices`, `compare_stations`, `get_price_history`, `calculate_refuelling_savings`, `get_provider_status`, `get_api_usage`, `refresh_prices`, `get_fuel_log_summary`, `log_fill_up`

```json
{
  "tankkoll": {
    "command": "docker",
    "args": ["exec", "-i", "-e", "FUEL_API_URL=http://127.0.0.1:8792", "<container-name>", "python", "/app/backend/mcp_server.py"]
  }
}
```

---

## Troubleshooting

- **`attempt to write a readonly database` / permission denied on `./data`:**
  The container runs as non-root UID `1000` (`appuser`). Fix bind-mount ownership on Linux:
  ```bash
  mkdir -p ./data && sudo chown -R 1000:1000 ./data
  ```
  *(Avoid opening the live `./data/fuel_tracker.db` directly as `root` on the host, which can leave root-owned `-wal`/`-shm` files.)*
- **No station-level pump prices appear:**
  Without `GOOGLE_MAPS_API_KEY` (or optional `HERE_API` with `FUEL_HERE_ENABLED=true`), TankKoll still shows `bensinstation.nu` chain list prices, 20+ years of historical benchmarks, My Vehicle, Discounts, and Fuel Log. Add `GOOGLE_MAPS_API_KEY` in `.env` (or your runtime secret injector) and restart for live station-level prices.
- **Reactivating HERE Fuel Prices (paid service):**
  HERE Fuel Prices API v3 is preserved in the backend and disabled by default (`FUEL_HERE_ENABLED=false`) so zero HERE API calls or charges occur even if an API key is present. To reactivate without code changes:
  1. Ensure you have an active **paid** HERE Fuel Prices billing plan and budget alert.
  2. Set `FUEL_HERE_ENABLED=true` and provide `HERE_API` (or `HERE_API_KEY`) at runtime (e.g. in `.env`, `docker-compose.override.yml`, or your secret injector such as Infisical).
  3. Rebuild/restart the container (`docker compose up -d --build`).
  4. Verify in **Settings → Data Sources & API Usage** that HERE controls, quota caps, Sweden regional live refresh, and Route Corridor Lookup reappear automatically.
  To disable again, set `FUEL_HERE_ENABLED=false`, remove `HERE_API` from runtime configuration, and restart.
- **History chart is empty right after first start:**
  The initial background benchmark sync takes ~15–30 seconds. Check `docker compose logs tankkoll` or click **Sync** inside the **History** tab.
- **GPS button says permission denied or unavailable:**
  Browsers require HTTPS (or `localhost`) for `navigator.geolocation`. Check your reverse proxy TLS and browser site permissions.
- **Port `8792` already in use:**
  Set `FUEL_PORT=8892` (or another free port) in `.env` and recreate the container.

---

## Security Notes

- Runs as non-root `appuser` (UID `1000`) with `no-new-privileges:true` and binds to `127.0.0.1` by default.
- Never stores secrets in Git or exposes API keys in API responses or logs.
- Enforces strict outbound HTTPS allowlists for webhook delivery, benchmark sync, and remote vehicle catalog refreshes.
- Set `FUEL_ADMIN_TOKEN` for remote access and terminate TLS at a trusted proxy. With the token enabled, the application and private APIs require authentication. CLI and MCP can use a bearer token or the `X-TankKoll-Token` header. Keep the upstream port private.

---

## Documentation

- [ARCHITECTURE.md](ARCHITECTURE.md) — System design & database layout
- [CHANGELOG.md](CHANGELOG.md) — Release history
- [ROADMAP.md](ROADMAP.md) — Planned & evaluated features
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — Licenses & data attributions
