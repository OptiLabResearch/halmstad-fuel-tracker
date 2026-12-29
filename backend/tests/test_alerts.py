from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.service import FuelTrackerService


def _iso_ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat().replace("+00:00", "Z")


def _insert_history(db: Database, station_id: str, fuel_type: str, price: float, hours_ago: float) -> None:
    with db._conn() as conn:
        conn.execute(
            """
            INSERT INTO price_history (
                station_id, fuel_type, provider, price_sek, price_kind, recorded_at, is_suspect
            ) VALUES (?, ?, 'here_fuel', ?, 'pump', ?, 0)
            """,
            (station_id, fuel_type, price, _iso_ago(hours_ago)),
        )


def test_drop_1d_alert_and_cooldown(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        telegram_bot_token="123456:SECRET_TOKEN",
        telegram_chat_id="-100999",
    )
    db = Database(tmp_path / "drop1d.db")
    svc = FuelTrackerService(cfg, db=db)
    db.upsert_station({"id": "s1", "name": "INGO Test", "brand": "INGO", "address": "Gatan 1", "lat": 56.67, "lon": 12.85})
    _insert_history(db, "s1", "bensin_95", 18.50, hours_ago=24)

    db.create_alert("bensin_95", 0.0, alert_type="drop_1d", drop_sek=0.30, window_days=1, cooldown_hours=24)

    # Small drop (0.15 kr/l) should NOT trigger
    svc.submit_manual_report("s1", "bensin_95", 18.35)
    assert db.list_alert_events() == []

    # Significant drop (0.40 kr/l) SHOULD trigger
    svc.submit_manual_report("s1", "bensin_95", 18.10)
    events = db.list_alert_events()
    assert len(events) == 1
    assert events[0]["delivery_status"] == "pending"
    assert events[0]["reference_price_sek"] == 18.50
    assert events[0]["drop_sek"] == 0.40
    assert "Dropped 0.40 kr/l" in events[0]["message"]

    # Minor further drop (0.02 kr/l) during cooldown should NOT spam
    svc.submit_manual_report("s1", "bensin_95", 18.08)
    assert len(db.list_alert_events()) == 1

    # Meaningful further drop (0.10 kr/l below last triggered) SHOULD re-trigger
    svc.submit_manual_report("s1", "bensin_95", 18.00)
    assert len(db.list_alert_events()) == 2


def test_drop_nd_alert_uses_rolling_peak_day_avg(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False)
    db = Database(tmp_path / "dropnd.db")
    svc = FuelTrackerService(cfg, db=db)
    db.upsert_station({"id": "s1", "name": "Preem Test", "brand": "Preem", "address": "Gatan 2", "lat": 56.67, "lon": 12.85})

    # Days ago: 3d ago avg 18.70, 2d ago avg 18.40
    _insert_history(db, "s1", "bensin_95", 18.70, hours_ago=72)
    _insert_history(db, "s1", "bensin_95", 18.40, hours_ago=48)

    db.create_alert("bensin_95", 0.0, alert_type="drop_nd", drop_sek=0.50, window_days=3, cooldown_hours=24)

    # Current 18.15 -> drop of 0.55 vs 3d high (18.70)
    svc.submit_manual_report("s1", "bensin_95", 18.15)
    events = db.list_alert_events()
    assert len(events) == 1
    assert events[0]["reference_price_sek"] == 18.70
    assert events[0]["drop_sek"] == 0.55
    assert "3d high" in events[0]["message"]


def test_telegram_delivery_and_secret_safety(tmp_path: Path):
    secret_token = "987654321:SUPER_SECRET_BOT_TOKEN"
    secret_chat = "-1001234567890"
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        telegram_bot_token=secret_token,
        telegram_chat_id=secret_chat,
    )
    db = Database(tmp_path / "tg.db")
    svc = FuelTrackerService(cfg, db=db)
    db.upsert_station({"id": "s1", "name": "INGO Test", "brand": "INGO", "address": "Gatan 1", "lat": 56.67, "lon": 12.85})
    db.create_alert("bensin_95", 19.0)
    svc.submit_manual_report("s1", "bensin_95", 18.0)

    # Mock HTTP 401 -> must fail and NEVER leak token in error
    mock_401 = httpx.Response(401, request=httpx.Request("POST", f"https://api.telegram.org/bot{secret_token}/sendMessage"))
    with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock_401)):
        sent_fail = asyncio.run(svc.dispatch_pending_alerts())
    assert sent_fail == 0
    ev = db.list_alert_events()[0]
    assert ev["delivery_status"] == "failed"
    assert secret_token not in (ev["last_delivery_error"] or "")
    assert "http_401" in (ev["last_delivery_error"] or "")

    # Mock HTTP 200 -> succeeds and marks sent
    mock_200 = httpx.Response(200, request=httpx.Request("POST", f"https://api.telegram.org/bot{secret_token}/sendMessage"))
    with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock_200)):
        sent_ok = asyncio.run(svc.dispatch_pending_alerts())
    assert sent_ok == 1
    assert db.list_alert_events()[0]["delivery_status"] == "sent"


def test_alerts_api_and_settings_redact_telegram_secrets(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        telegram_bot_token="111:SECRET",
        telegram_chat_id="222333",
    )
    app = create_app(cfg, db=Database(tmp_path / "api.db"))
    with TestClient(app) as client:
        s = client.get("/api/settings").json()
        assert s["telegram_configured"] is True
        assert "111:SECRET" not in str(s)
        assert "222333" not in str(s)

        # Missing drop_sek rejected
        bad = client.post("/api/alerts", json={"fuel_type": "bensin_95", "alert_type": "drop_1d"})
        assert bad.status_code == 400

        # Valid 1-day and 3-day drop alerts created
        r1 = client.post("/api/alerts", json={"fuel_type": "bensin_95", "alert_type": "drop_1d", "drop_sek": 0.30})
        assert r1.status_code == 200
        assert r1.json()["alert_type"] == "drop_1d"
        assert r1.json()["window_days"] == 1

        r2 = client.post("/api/alerts", json={"fuel_type": "bensin_95", "alert_type": "drop_nd", "drop_sek": 0.50, "window_days": 3})
        assert r2.status_code == 200
        assert r2.json()["alert_type"] == "drop_nd"
        assert r2.json()["window_days"] == 3

        # PATCH updates drop threshold, window days, cooldown, enabled state
        aid = r2.json()["id"]
        p = client.patch(
            f"/api/alerts/{aid}",
            json={"drop_sek": 0.65, "window_days": 5, "cooldown_hours": 12, "enabled": False},
        )
        assert p.status_code == 200
        pj = p.json()
        assert pj["drop_sek"] == 0.65
        assert pj["window_days"] == 5
        assert pj["cooldown_hours"] == 12
        assert pj["enabled"] == 0

        # Non-existent alert returns 404
        assert client.patch("/api/alerts/99999", json={"drop_sek": 0.40}).status_code == 404

        # Invalid fuel_type rejected with 400
        bad_fuel = client.post("/api/alerts", json={"fuel_type": "jet_fuel", "alert_type": "drop_1d", "drop_sek": 0.30})
        assert bad_fuel.status_code == 400

        # Boundary drop_sek=0.05 accepted (matches frontend min="0.05")
        edge = client.post("/api/alerts", json={"fuel_type": "bensin_95", "alert_type": "drop_1d", "drop_sek": 0.05})
        assert edge.status_code == 200
        assert edge.json()["drop_sek"] == 0.05


def test_alert_uses_raw_pump_price_not_discounted_effective_price(tmp_path: Path):
    cfg = Settings(data_dir=tmp_path, enable_scheduler=False)
    db = Database(tmp_path / "pump_vs_eff.db")
    svc = FuelTrackerService(cfg, db=db)

    # Preem has higher pump price (18.49) but qualifies for member discount when enabled
    db.upsert_station({"id": "preem-1", "name": "Preem A", "brand": "Preem", "address": "Gatan 1", "lat": 56.67, "lon": 12.85})
    db.upsert_station({"id": "ingo-1", "name": "INGO B", "brand": "INGO", "address": "Gatan 2", "lat": 56.671, "lon": 12.851})
    svc.update_discount_profile({"memberships": {"preem_member": True}})

    _insert_history(db, "ingo-1", "bensin_95", 18.60, hours_ago=24)
    db.create_alert("bensin_95", 0.0, alert_type="drop_1d", drop_sek=0.50, window_days=1, cooldown_hours=24)

    svc.submit_manual_report("preem-1", "bensin_95", 18.49)
    # Only INGO has a genuine >= 0.50 pump-price drop (18.60 -> 17.99 = 0.61)
    svc.submit_manual_report("ingo-1", "bensin_95", 17.99)

    events = db.list_alert_events()
    assert len(events) == 1
    assert events[0]["station_id"] == "ingo-1"
    assert events[0]["price_sek"] == 17.99


def test_threshold_alert_retriggers_after_cooldown_and_telegram_ok_false(tmp_path: Path):
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        telegram_bot_token="123:SECRET",
        telegram_chat_id="-100123",
    )
    db = Database(tmp_path / "tg_ok_false.db")
    svc = FuelTrackerService(cfg, db=db)
    db.upsert_station({"id": "s1", "name": "INGO Test", "brand": "INGO", "address": "Gatan 1", "lat": 56.67, "lon": 12.85})
    alert = db.create_alert("bensin_95", 18.50, cooldown_hours=24)

    # First trigger
    svc.submit_manual_report("s1", "bensin_95", 18.00)
    assert len(db.list_alert_events()) == 1

    # Telegram HTTP 200 with ok:false must be treated as failed
    mock_ok_false = httpx.Response(
        200,
        json={"ok": False, "description": "Bad Request"},
        request=httpx.Request("POST", "https://api.telegram.org/bot123:SECRET/sendMessage"),
    )
    with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=mock_ok_false)):
        assert asyncio.run(svc.dispatch_pending_alerts()) == 0
    assert db.list_alert_events()[0]["delivery_status"] == "failed"
    assert db.list_alert_events()[0]["last_delivery_error"] == "telegram:telegram_api_error"

    # Simulate cooldown expired -> same price below threshold MUST re-trigger
    with db._conn() as conn:
        conn.execute(
            "UPDATE alerts SET last_triggered_at = ? WHERE id = ?",
            (_iso_ago(26), alert["id"]),
        )
    svc.submit_manual_report("s1", "bensin_95", 18.00)
    assert len(db.list_alert_events()) == 2
