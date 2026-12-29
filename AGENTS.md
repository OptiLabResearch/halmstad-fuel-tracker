# AGENTS.md — TankKoll

Guide for AI agents and contributors working on this repository. Keep changes minimal, verified, and free of secrets.

## Architecture & Commands
- **App stack:** FastAPI backend (`backend/app/`), zero-build SPA frontend (`frontend/`), SQLite WAL database (`data/fuel_tracker.db`).
- **Local run / build:** `cp .env.example .env && docker compose up -d --build`
- **Tests:** `docker compose exec tankkoll pytest /app/backend/tests/ -q` (or locally with `PYTHONPATH=backend pytest backend/tests/ -q`).
- **JS syntax check:** `node --check frontend/app.js`
- **Personal deployment overrides:** Keep host-specific Compose settings (reverse proxy URLs, labels, container names, secret injection) in gitignored `docker-compose.override.yml`.

## Secrets & Security
- Never hardcode, print, log, or commit API keys, webhook URLs, tokens, or `.env` files.
- Mutating endpoints respect optional `FUEL_ADMIN_TOKEN`.
- Outbound URLs for benchmarks, vehicle catalog refresh, and webhooks use strict HTTPS allowlists.
- Keep `data/fuel_tracker.db` owned by UID `1000` (`appuser`). Do not open the live DB directly as `root` on the host.

## Key Conventions
- **Keep the landing Overview clean:** No API call counters or provider status banners on the Overview table. Provider quotas live in the **Settings** tab.
- **Units & language:** English UI with Swedish units: **SEK**, **km**, **L**, **`kr/l`**, **`L/10km`**. Keep `consumption_l_per_100km` in backend API for compatibility.
- **Hard local quota caps & feature flags:** `FUEL_HERE_ENABLED` defaults to `false` (HERE Fuel Prices is a paid service; zero HERE calls allowed when disabled). Google Places is the primary live pump price provider. Defaults `GOOGLE=800/mo`, `HERE=500/mo`, `TOMTOM=200/mo`. Do not remove the startup fetch guard in `_scheduler_loop()`.
- **Cache busting:** Middleware sets `Cache-Control: no-cache, must-revalidate` on `/static/`. Bump `?v=` query strings in `frontend/index.html` when changing frontend assets.
- **Data separation:** Never mix B2B list prices or EU WOB averages into local `price_history`. Keep `vehicle_catalog` strictly decoupled from `user_vehicles` (use deterministic `catalog_key`).
- **Discounts:** Seed rules live in `backend/data/discounts.json`; never invent unverified discount rates. Use `Europe/Stockholm` for campaign expiration.

## Quick Map
- `backend/app/main.py` — FastAPI REST API, static mount, OpenAPI (`/api/docs`)
- `backend/app/service.py` — orchestration, scheduler, OSRM routing, remote/corridor lookups, webhooks
- `backend/app/db.py` — SQLite WAL schema, migrations & CRUD
- `backend/app/providers/` — `here_fuel.py`, `google_places.py`, `bensinstation_nu.py`, `tomtom_places.py`, `benchmark_history.py`
- `backend/app/vehicles.py` — offline CC BY 4.0 catalog loader, bounds validator, personalized cost & detour math
- `backend/app/history_analytics.py` — anomalies, curated events, weekday & seasonal stats
- `backend/app/discounts.py` — membership, loyalty tier, campaign, free-litre & cashback engine
- `backend/app/fuel_log.py` — 2-of-3 pump solver, partial/missed-fill consumption math
- `backend/app/receipt_ocr.py` — optional Gemini / OpenAI-compatible Vision OCR for fill-up photos
- `backend/app/matcher.py` — cross-provider station deduplication & Haversine
- `backend/app/cli.py` — `tankkoll` CLI (`python -m app.cli`)
- `backend/mcp_server.py` — 10 stdio MCP tools
- `frontend/` — zero-build SPA (`index.html`, `styles.css`, `app.js`, `favicon.svg`, `manifest.webmanifest`)
