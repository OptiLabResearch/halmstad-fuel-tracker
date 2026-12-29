from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.discounts import DEFAULT_DISCOUNT_PROFILE, evaluate_station_discount

SEED_PATH = Path(__file__).resolve().parent.parent / "data" / "discounts.json"
RULES = json.loads(SEED_PATH.read_text(encoding="utf-8"))
STHLM = ZoneInfo("Europe/Stockholm")


def _profile(**overrides):
    p = json.loads(json.dumps(DEFAULT_DISCOUNT_PROFILE))
    for k, v in overrides.items():
        if isinstance(v, dict) and k in p:
            p[k].update(v)
        else:
            p[k] = v
    return p


def test_preem_campaign_active_and_expires_stockholm():
    st = {"id": "p1", "brand": "Preem", "name": "Preem Halmstad", "open_24x7": False}
    prof = _profile(memberships={"preem_member": True}, cards={"preem_mastercard": True})

    # Active on 2026-12-28 (no double-count with Mastercard 0.25!)
    d_active = evaluate_station_discount(
        st, "bensin_95", 18.34, 50.0, RULES, prof, datetime(2026, 12, 28, 12, 0, tzinfo=STHLM)
    )
    assert d_active["discount_per_litre_sek"] == 1.0
    assert d_active["effective_price_sek"] == 17.34
    assert d_active["immediate_savings_sek"] == 50.0
    assert d_active["campaign_expires"] == "2026-12-31"

    # Expired on 2027-01-01 -> falls back to Mastercard 0.25 staffed
    d_exp = evaluate_station_discount(
        st, "bensin_95", 18.34, 50.0, RULES, prof, datetime(2027, 1, 1, 0, 5, tzinfo=STHLM)
    )
    assert d_exp["discount_per_litre_sek"] == 0.25
    assert d_exp["effective_price_sek"] == 18.09


def test_circlek_welcome_and_unverified_tiers():
    st = {"id": "c1", "brand": "Circle K", "name": "Circle K Sannarp", "open_24x7": False}
    prof = _profile(
        memberships={"circlek_extra": True},
        circlek_registered_date="2026-12-01",
        circlek_welcome_remaining=2,
        circlek_visits_90d=10,
    )
    d = evaluate_station_discount(
        st, "diesel", 22.29, 50.0, RULES, prof, datetime(2026, 12, 28, 10, 0, tzinfo=STHLM)
    )
    assert d["discount_per_litre_sek"] == 0.50

    # After 2 months welcome expired; falls back to user-confirmed Tier 2 (10 visits -> 0.20 kr/l)
    d2 = evaluate_station_discount(
        st, "diesel", 22.29, 50.0, RULES, prof, datetime(2027, 3, 1, 10, 0, tzinfo=STHLM)
    )
    assert d2["discount_per_litre_sek"] == 0.20


def test_okq8_cashback_separate_and_no_double_count_with_carpay():
    st = {"id": "o1", "brand": "OKQ8", "name": "OKQ8 Halmstad", "open_24x7": False}
    prof_mem = _profile(memberships={"ok_member": True}, include_cashback_in_ranking=False)
    d = evaluate_station_discount(st, "bensin_95", 18.34, 50.0, RULES, prof_mem)
    assert d["discount_per_litre_sek"] == 0.0
    assert d["cashback_per_litre_sek"] == 0.25
    assert d["cashback_total_sek"] == 12.50
    assert d["ranking_total_sek"] == d["effective_total_sek"]

    # When opted in, cashback lowers ranking_total_sek
    prof_rank = _profile(memberships={"ok_member": True}, include_cashback_in_ranking=True)
    d_rank = evaluate_station_discount(st, "bensin_95", 18.34, 50.0, RULES, prof_rank)
    assert d_rank["ranking_total_sek"] == round(d_rank["effective_total_sek"] - 12.50, 2)

    # With CarPay too, do NOT combine OKQ8 cashback with CarPay immediate discount
    prof_both = _profile(memberships={"ok_member": True}, cards={"carpay": True})
    d_both = evaluate_station_discount(st, "bensin_95", 18.34, 50.0, RULES, prof_both)
    assert d_both["discount_per_litre_sek"] == 0.10
    assert d_both["cashback_per_litre_sek"] == 0.0


def test_ingo_free_litres_and_tanka_bonus():
    ingo = {"id": "i1", "brand": "INGO", "name": "INGO", "open_24x7": True}
    d_ingo = evaluate_station_discount(
        ingo, "bensin_95", 18.09, 50.0, RULES, _profile(ingo_free_litres=10.0)
    )
    assert d_ingo["free_litres_used"] == 10.0
    assert d_ingo["immediate_savings_sek"] == 180.90

    tanka = {"id": "t1", "brand": "Tanka", "name": "Tanka", "open_24x7": True}
    d_tanka = evaluate_station_discount(
        tanka, "bensin_95", 18.19, 50.0, RULES, _profile(cards={"carpay": True}, tanka_bonus_balance_sek=50.0)
    )
    assert d_tanka["discount_per_litre_sek"] == 0.10
    assert d_tanka["bonus_used_sek"] == 50.0
    assert d_tanka["effective_total_sek"] == round((18.09 * 50.0) - 50.0, 2)
