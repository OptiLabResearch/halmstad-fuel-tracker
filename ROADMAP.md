# Roadmap

## Completed
- [x] Real API validation & comparison (Google, HERE, TomTom, Swedish sites)
- [x] Multi-provider backend with hard quota caps & startup fetch guard
- [x] Clean emerald dashboard with interactive Leaflet map, responsive mobile menu & dark/light themes
- [x] Discount & membership engine (`Europe/Stockholm` campaign expiration)
- [x] Fuel Log & Driving Analytics (`L/10km`, 2-of-3 solver, receipt paste parser, CSV import/export)
- [x] Optional Fuel Log photo OCR (`receipt_ocr.py`, Gemini Flash / OpenAI-compatible, client-side resize + EXIF date)
- [x] Searchable on-demand Sweden location picker, browser GPS button & route corridor lookup
- [x] History v2: 20-year EU WOB / OKQ8 benchmarks, tax wedge, curated events & seasonality stats
- [x] My Vehicle tab: offline CC BY 4.0 catalog (26,335 variants), personalized cost dashboard & detour calculator
- [x] Client-side Swedish license plate quick lookup (`car.info` & `biluppgifter.se`)
- [x] 10-tool MCP server (`backend/mcp_server.py`) & CLI (`backend/app/cli.py`)
- [x] GitHub Actions multi-arch (`amd64` / `arm64`) GHCR workflow & open-source packaging

## Future / Nice to Have
- [ ] Add desktop & mobile screenshots under `docs/screenshots/`
- [ ] Expand `parse-receipt` to support bulk multi-receipt paste
- [ ] Request TomTom Automotive Fuel Prices API approval if TomTom price coverage is ever desired
- [ ] Add automated Playwright visual screenshot checks for desktop & mobile
- [ ] **History & Analytics (intentionally deferred):**
  - [ ] Intraday / hour-of-day pump price analysis (requires ≥ 90 days of local `here_fuel` data)
  - [ ] EU Weekly Oil Bulletin direct `.xlsx` fallback parser if `fuel-prices.eu` D1 ever stalls
  - [ ] Preem B2B `.xls` integration (`xlrd` dep) for `bensin_98` / `hvo100`
  - [ ] SCB KPI (`KPI2020COICOPM`) inflation-adjusted real-price toggle for 10–20 year views
  - [ ] Stale-price suppression for `here_fuel` (demote station prices unchanged >14 days or lagging major tax jumps)
  - [ ] *Skipped by design:* Fully automated news/GDELT/LLM event discovery (noise/hallucination risk), Circle K B2B `.xls` (~1 mo lag), Drivkraft Sverige / `bensinpriser.nu` scraping (SPA / HTTP 403), ML price forecasting, and holiday "buy now" alerts
- [ ] **My Vehicle & Vehicle Database (evaluated / deferred):**
  - [ ] EEA CO₂ (`discodata.eea.europa.eu`) WLTP CO₂ enrichment for newer MY22+ models where `cardata.wiki` lacks `tank_litres`
  - [ ] Optional scheduled `tankkoll sync-vehicles --remote` check
  - [ ] *Excluded by evaluation:* `vehiclesdb/vehiclesdb`, `autoseeker.eu`, `gor3a/vehicle-makes-models`, RDW Open Data, US EPA `fueleconomy.gov`, UK VCA, and Swedish Transportstyrelsen individual reg-plate API


## Audit remediation

- [x] Protect historical vehicle references and commit fuel records with linked expenses.
- [x] Require configured owner authentication on private reads and writes.
- [x] Correct cross-vehicle calculations, depreciation, and complete ledger totals.
- [x] Enforce persisted provider budgets and check storage readiness.
- [x] Add versioned spreadsheet-safe CSV, import previews, and settled SEK amounts.
- [x] Retry failed alert channels independently and preserve successful acknowledgments.
- [x] Add locked dependencies, advisory and browser CI checks, pre-parse request limits, and a read-only runtime.
- [x] Improve mobile price access, partial Sweden failures, source freshness and budget display.
- [x] Verify an isolated restore from a deployment snapshot and a full ZIP with integrity checks.
- [x] Exercise a 5,001-expense fixture and mixed reads at the deployment's 256 MiB / 0.5 CPU limit.
- [ ] Verify an off-host backup schedule and rehearse a restore on a separate host.
- [ ] Data rights and legacy provider retention review deferred at the owner's request.
