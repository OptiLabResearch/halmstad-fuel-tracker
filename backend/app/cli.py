from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

import httpx

from .config import get_settings
from .service import FuelTrackerService

DEFAULT_API_URL = os.environ.get("FUEL_API_URL", "http://127.0.0.1:8792").rstrip("/")
ADMIN_TOKEN = os.environ.get("FUEL_ADMIN_TOKEN", "").strip()


def _headers() -> dict[str, str]:
    return {"X-TankKoll-Token": ADMIN_TOKEN} if ADMIN_TOKEN else {}


def _api_call(method: str, path: str, *, params: dict | None = None, json_body: dict | None = None, timeout: float = 30.0):
    clean = {k: v for k, v in (params or {}).items() if v is not None}
    with httpx.Client(timeout=timeout) as client:
        r = client.request(method, f"{DEFAULT_API_URL}{path}", params=clean, json=json_body, headers=_headers())
        r.raise_for_status()
        return r.json()


def _refresh_failed(res: dict) -> bool:
    if not res.get("ok", False):
        return True
    results = res.get("results") or {}
    return any(not v.get("ok", False) for v in results.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="tankkoll", description="TankKoll Halmstad CLI")
    parser.add_argument("--direct", action="store_true", help="Run directly against local SQLite instead of HTTP API")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ch = sub.add_parser("cheapest", help="Show cheapest stations")
    p_ch.add_argument("--fuel", default="bensin_95")
    p_ch.add_argument("--limit", type=int, default=5)
    p_ch.add_argument("--json", action="store_true")

    p_st = sub.add_parser("stations", help="List stations")
    p_st.add_argument("--fuel", default="bensin_95")
    p_st.add_argument("--brand", default=None)
    p_st.add_argument("--max-km", type=float, default=None)

    p_ref = sub.add_parser("refresh", help="Refresh prices from providers")
    p_ref.add_argument("--provider", action="append", help="Specific provider (repeatable, requires --direct)")

    sub.add_parser("providers", help="Show provider status and quotas")
    sub.add_parser("usage", help="Show monthly API usage")

    p_sav = sub.add_parser("savings", help="Calculate net refuelling savings")
    p_sav.add_argument("--fuel", default="bensin_95")
    p_sav.add_argument("--tank", type=float, default=None)
    p_sav.add_argument("--consumption", type=float, default=None)

    p_rep = sub.add_parser("report", help="Submit manual pump price")
    p_rep.add_argument("station_id")
    p_rep.add_argument("fuel_type")
    p_rep.add_argument("price_sek", type=float)

    p_sync = sub.add_parser("sync-benchmarks", help="Sync EU WOB D1, OKQ8 B2B, Brent, and USD/SEK history")
    p_sync.add_argument("--force", action="store_true")

    p_vsync = sub.add_parser("sync-vehicles", help="Refresh bundled cardata.wiki (CC BY 4.0) vehicle catalog")
    p_vsync.add_argument("--remote", action="store_true", help="Re-download from cardata.wiki instead of reloading bundled file")

    args = parser.parse_args(argv)

    # Prefer the running local HTTP service for cache/lock consistency (L09)
    if not args.direct:
        try:
            if args.cmd == "refresh":
                if args.provider:
                    print("Note: --provider requires --direct mode.", file=sys.stderr)
                    return 2
                res = _api_call("POST", "/api/refresh", timeout=60.0)
                print(json.dumps(res, ensure_ascii=False, indent=2))
                return 1 if _refresh_failed(res) else 0

            if args.cmd == "providers":
                data = _api_call("GET", "/api/providers")
                print(json.dumps(data.get("providers", []), ensure_ascii=False, indent=2))
                return 0

            if args.cmd == "usage":
                data = _api_call("GET", "/api/providers")
                rows = [
                    {
                        "provider": p["name"],
                        "month_calls": p["month_calls"],
                        "monthly_limit": p["monthly_limit"],
                        "quota_remaining": p["quota_remaining"],
                        "last_error": p["last_error"],
                    }
                    for p in data.get("providers", [])
                ]
                print(json.dumps(rows, ensure_ascii=False, indent=2))
                return 0

            if args.cmd == "cheapest":
                data = _api_call("GET", "/api/stations", params={"fuel": args.fuel, "only_with_price": True, "sort": "price"})
                items = data.get("stations", [])[: args.limit]
                if args.json:
                    print(json.dumps(items, ensure_ascii=False, indent=2))
                else:
                    for i, s in enumerate(items, 1):
                        sp = s["selected_price"]
                        eff = (s.get("discount") or {}).get("effective_price_sek", sp["price_sek"])
                        print(
                            f"{i}. {s['name']} ({s['brand']}) — {eff:.2f} kr/l "
                            f"· {s['distance_km']:.1f} km · {sp['provider']}"
                        )
                return 0

            if args.cmd == "stations":
                data = _api_call("GET", "/api/stations", params={"fuel": args.fuel, "brand": args.brand, "max_distance_km": args.max_km, "sort": "price"})
                for s in data.get("stations", []):
                    sp = s.get("selected_price")
                    pr = f"{sp['price_sek']:.2f} kr/l ({sp['provider']})" if sp else "missing"
                    print(f"{s['id']}: {s['name']} · {s['distance_km']:.1f} km · {pr}")
                return 0

            if args.cmd == "savings":
                data = _api_call("GET", "/api/savings", params={"fuel": args.fuel, "tank_size_l": args.tank, "consumption_l_per_100km": args.consumption})
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0

            if args.cmd == "report":
                data = _api_call("POST", "/api/reports", json_body={"station_id": args.station_id, "fuel_type": args.fuel_type, "price_sek": args.price_sek})
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0

            if args.cmd == "sync-benchmarks":
                data = _api_call("POST", "/api/history/sync", params={"force": str(args.force).lower()}, timeout=120.0)
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0 if data.get("ok") else 1

            if args.cmd == "sync-vehicles":
                data = _api_call("POST", "/api/vehicles/import", params={"remote": str(args.remote).lower()}, timeout=120.0)
                print(json.dumps(data, ensure_ascii=False, indent=2))
                return 0
        except httpx.HTTPError as exc:
            print(f"API error: {exc}", file=sys.stderr)
            return 1

    # Direct maintenance mode
    svc = FuelTrackerService(get_settings())
    if args.cmd == "refresh":
        res = asyncio.run(svc.refresh_all(providers=args.provider, manual=False))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 1 if _refresh_failed(res) else 0

    if args.cmd == "providers":
        print(json.dumps(svc.get_provider_status(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "usage":
        rows = [
            {
                "provider": p["name"],
                "month_calls": p["month_calls"],
                "monthly_limit": p["monthly_limit"],
                "quota_remaining": p["quota_remaining"],
                "last_error": p["last_error"],
            }
            for p in svc.get_provider_status()
        ]
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "cheapest":
        items = svc.list_stations(fuel=args.fuel, only_with_price=True, sort="price")[: args.limit]
        if args.json:
            print(json.dumps(items, ensure_ascii=False, indent=2))
        else:
            for i, s in enumerate(items, 1):
                sp = s["selected_price"]
                print(
                    f"{i}. {s['name']} ({s['brand']}) — {sp['price_sek']:.2f} kr/l "
                    f"· {s['distance_km']:.1f} km · {sp['provider']}"
                )
        return 0

    if args.cmd == "stations":
        items = svc.list_stations(fuel=args.fuel, brand=args.brand, max_distance_km=args.max_km, sort="price")
        for s in items:
            sp = s.get("selected_price")
            pr = f"{sp['price_sek']:.2f} kr/l ({sp['provider']})" if sp else "missing"
            print(f"{s['id']}: {s['name']} · {s['distance_km']:.1f} km · {pr}")
        return 0

    if args.cmd == "savings":
        print(json.dumps(svc.calculate_savings(args.fuel, args.tank, args.consumption), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "report":
        try:
            print(json.dumps(svc.submit_manual_report(args.station_id, args.fuel_type, args.price_sek), ensure_ascii=False, indent=2))
            return 0
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if args.cmd == "sync-benchmarks":
        res = asyncio.run(svc.sync_benchmarks(force=args.force))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    if args.cmd == "sync-vehicles":
        if args.remote:
            res = asyncio.run(svc.sync_vehicle_catalog_remote())
        else:
            res = svc.reload_vehicle_catalog_from_bundle()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
