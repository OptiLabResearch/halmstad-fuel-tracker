# Third-Party Notices & Data Licenses

TankKoll's source code is licensed under the [MIT License](LICENSE). Third-party datasets, external APIs, and software libraries retain their respective licenses and terms below.

## Bundled Data (Included in Repository)

| Dataset / File | Source | License | Redistribution Notes |
| --- | --- | --- | --- |
| `backend/data/vehicles_catalog.csv.gz` | [cardata.wiki](https://cardata.wiki) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Validated, cleaned subset (26,335 variants, 44 makes). Redistribution permitted with attribution. Attribution is displayed in the **My Vehicle** tab and recorded in `vehicles_catalog_meta.json`. |
| `backend/data/discounts.json` | Public Swedish fuel chain membership/campaign pages (links inside file) | Factual data | Original structured summary with official `source_url` links. Verify current rates with each chain. |
| `backend/data/market_events.json` | Curated historical summaries of oil, FX & Swedish fuel-tax policy events | Original text (MIT) | Concise original summaries linking to primary public sources. |
| `backend/data/swedish_regions.geojson`, `backend/data/swedish_municipalities.geojson` | SCB / Lantmäteriet via [okfse/sweden-geojson](https://github.com/okfse/sweden-geojson) | See upstream terms | Source attribution shown in the Sweden view. |
| `backend/data/insurance_benchmarks.json` | Insurers and comparison services identified in the dataset | Published factual benchmarks | Reference averages only. They are unsuitable as personalized quotes. |

## Runtime-Fetched Free Data (Not Bundled in Repository)

| Data Source | Provider / URL | License / Policy |
| --- | --- | --- |
| EU Weekly Oil Bulletin (Sweden D1 panel & tax wedge) | European Commission, compiled by [fuel-prices.eu](https://www.fuel-prices.eu/) | CC BY 4.0 |
| OKQ8 Företag daily business list prices (`.xlsx`) | [OKQ8](https://www.okq8.se/foretag/priser/) | Publicly published reference list prices; fetched at low frequency into local SQLite. |
| Brent crude daily spot price | [datasets/oil-prices](https://github.com/datasets/oil-prices) | Open Data / Public Domain (PDDL) — confirm upstream source terms for commercial redistribution. |
| USD/SEK daily exchange rates | [Frankfurter](https://www.frankfurter.dev/) (ECB) & [Sveriges Riksbank SWEA API](https://api.riksbank.se/) | Open/public APIs. |
| Recommended chain list prices | [bensinstation.nu](https://www.bensinstation.nu/) | Publicly displayed city list prices; polled sparingly (max every 6h). |
| Geocoding & reverse geocoding | [OpenStreetMap Nominatim](https://nominatim.openstreetmap.org/) | ODbL 1.0 · Enforced 1 req/s rate limit, custom `User-Agent`, cached locally. |
| Driving road distances & routes | [OSRM](https://project-osrm.org/) (`router.project-osrm.org`) | OpenStreetMap data (ODbL 1.0). |
| Map tiles | [OpenStreetMap](https://www.openstreetmap.org/copyright) | © OpenStreetMap contributors (ODbL 1.0). |

## Optional Bring-Your-Own-Key APIs (No Data Bundled)

TankKoll does **not** redistribute any data from these services. Users supply their own API keys and must comply with each provider's terms of service:

- **Google Places API (New):** Governed by the [Google Maps Platform Terms of Service](https://cloud.google.com/maps-platform/terms), which restrict long-term caching/storage of Places content. By default, `FUEL_GOOGLE_STORE_HISTORY=false` keeps Google fuel prices strictly in memory (6-hour TTL).
- **HERE Fuel Prices API v3:** Governed by the [HERE Developer Terms](https://legal.here.com/).
- **TomTom Search API:** Used for station discovery only; governed by [TomTom Developer Terms](https://developer.tomtom.com/).

## External Links (No Scraping / No Data Stored)

- Swedish license plate lookup buttons open [car.info](https://www.car.info/) or [biluppgifter.se](https://biluppgifter.se/) in a new browser tab when explicitly clicked by the user.

## Software Libraries

### Backend (`backend/requirements.txt`)
- **FastAPI** — MIT
- **Uvicorn** — BSD-3-Clause
- **HTTPX** — BSD-3-Clause
- **Pydantic** & **Pydantic Settings** — MIT
- **MCP Python SDK** (`mcp`) — MIT
- **pytest** — MIT

### Frontend (Loaded via CDN in `frontend/index.html`)
- **Leaflet 1.9.4** — BSD-2-Clause
- **Chart.js 4.4.4** — MIT
- **chartjs-plugin-annotation 3.1.0** — MIT
