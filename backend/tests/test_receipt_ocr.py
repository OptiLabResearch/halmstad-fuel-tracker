from __future__ import annotations

import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import Database
from app.main import create_app
from app.receipt_ocr import (
    _RateLimiter,
    decode_and_validate_images,
    get_ocr_status,
    reconcile_ocr_result,
)

# Minimal valid magic-byte payloads
FAKE_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
FAKE_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _make_client(tmp_path: Path, **cfg_overrides) -> TestClient:
    db = Database(tmp_path / "test.db")
    cfg = Settings(
        data_dir=tmp_path,
        enable_scheduler=False,
        seed_sample_data=False,
        strict_outbound_urls=False,
        **cfg_overrides,
    )
    app = create_app(app_settings=cfg, db=db)
    return TestClient(app)


def test_decode_and_validate_images_valid_and_invalid():
    ok = decode_and_validate_images([(_b64(FAKE_JPEG), "image/jpeg"), (_b64(FAKE_PNG), "image/png")])
    assert len(ok) == 2
    assert ok[0][1] == "image/jpeg"
    assert ok[1][1] == "image/png"

    # Data URL prefix stripped cleanly
    ok_prefix = decode_and_validate_images([(f"data:image/jpeg;base64,{_b64(FAKE_JPEG)}", "image/jpg")])
    assert ok_prefix[0][1] == "image/jpeg"

    # Spoofed magic bytes rejected
    with pytest.raises(ValueError, match="do not match"):
        decode_and_validate_images([(_b64(b"not a real jpeg file"), "image/jpeg")])

    # Unsupported MIME rejected
    with pytest.raises(ValueError, match="unsupported type"):
        decode_and_validate_images([(_b64(FAKE_PNG), "image/gif")])

    # Too many images rejected
    with pytest.raises(ValueError, match="at most 2"):
        decode_and_validate_images([(_b64(FAKE_JPEG), "image/jpeg")] * 3, max_images=2)


def test_reconcile_ocr_result_swedish_formats_and_checks():
    res = reconcile_ocr_result(
        {
            "filled_at": "2026.12.21 17:11",
            "brand": "ingo",
            "fuel_type": "E10",
            "odometer_km": "88 950",
            "litres": "38,60",
            "pump_price_sek": "18,14",
            "total_paid_sek": "700,20",
            "detected_sources": ["pump_display", "dashboard"],
            "confidence": "high",
            "warnings": [],
        },
        latest_odometer_km=88000,
    )
    assert res["filled_at"] == "2026-12-21T17:11"
    assert res["brand"] == "INGO"
    assert res["station_name"] == "INGO"
    assert res["fuel_type"] == "bensin_95"
    assert res["odometer_km"] == 88950
    assert res["litres"] == 38.6
    assert res["effective_price_sek"] == 18.14
    assert res["total_paid_sek"] == 700.2
    assert res["warnings"] == []


def test_reconcile_ocr_result_flags_trip_meter_and_math_mismatch():
    res = reconcile_ocr_result(
        {
            "fuel_type": "Evolution Diesel",
            "odometer_km": 412,
            "litres": 40.0,
            "effective_price_sek": 18.50,
            "total_paid_sek": 690.00,
            "detected_sources": ["dashboard", "receipt"],
            "confidence": "medium",
        },
        latest_odometer_km=91200,
    )
    assert res["fuel_type"] == "diesel"
    assert any("trip meter" in w for w in res["warnings"])
    assert any("Check math" in w for w in res["warnings"])


def test_ocr_status_and_disabled_503(tmp_path: Path):
    client = _make_client(tmp_path, ocr_api_key="", ocr_base_url="")
    status = client.get("/api/fuel-log/ocr-status")
    assert status.status_code == 200
    assert status.json()["enabled"] is False
    assert get_ocr_status(Settings(ocr_api_key="", ocr_base_url=""))["enabled"] is False

    resp = client.post(
        "/api/fuel-log/scan-images",
        json={"images": [{"data_base64": _b64(FAKE_JPEG), "mime_type": "image/jpeg"}]},
    )
    assert resp.status_code == 503


def test_scan_images_gemini_success_and_fallback(tmp_path: Path):
    client = _make_client(
        tmp_path,
        ocr_provider="gemini",
        ocr_api_key="test-secret-key",
        ocr_model="gemini-3.5-flash-lite",
        ocr_fallback_model="gemini-3.1-flash-lite",
    )
    status = client.get("/api/fuel-log/ocr-status").json()
    assert status["enabled"] is True
    assert status["provider"] == "gemini"
    assert "test-secret-key" not in str(status)

    busy_resp = MagicMock()
    busy_resp.status_code = 503

    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": """```json
{
  "filled_at": "2026-12-28T14:22",
  "station_name": "St1 Halmstad",
  "brand": "St1",
  "fuel_type": "bensin_95",
  "odometer_km": 92345,
  "litres": 42.10,
  "pump_price_sek": 17.89,
  "discount_sek": 0,
  "effective_price_sek": 17.89,
  "total_paid_sek": 753.17,
  "detected_sources": ["pump_display", "dashboard"],
  "confidence": "high",
  "warnings": []
}
```"""
                        }
                    ]
                }
            }
        ]
    }

    mock_post = AsyncMock(side_effect=[busy_resp, ok_resp])
    with patch("app.receipt_ocr.httpx.AsyncClient.post", mock_post):
        resp = client.post(
            "/api/fuel-log/scan-images",
            json={
                "images": [
                    {"data_base64": _b64(FAKE_JPEG), "mime_type": "image/jpeg"},
                    {"data_base64": _b64(FAKE_PNG), "mime_type": "image/png"},
                ]
            },
        )
    assert resp.status_code == 200
    data = resp.json()
    assert data["brand"] == "St1"
    assert data["odometer_km"] == 92345
    assert data["litres"] == 42.1
    assert data["model_used"] == "gemini-3.1-flash-lite"
    assert data["images_scanned"] == 2
    assert mock_post.call_count == 2


def test_scan_images_hides_api_key_on_error(tmp_path: Path):
    secret = "dummy-ocr-token-12345"
    client = _make_client(tmp_path, ocr_provider="gemini", ocr_api_key=secret)
    err_resp = MagicMock()
    err_resp.status_code = 403
    with patch("app.receipt_ocr.httpx.AsyncClient.post", AsyncMock(return_value=err_resp)):
        resp = client.post(
            "/api/fuel-log/scan-images",
            json={"images": [{"data_base64": _b64(FAKE_JPEG), "mime_type": "image/jpeg"}]},
        )
    assert resp.status_code == 502
    assert secret not in resp.text


def test_rate_limiter_enforces_window():
    rl = _RateLimiter(max_calls=2, window_s=60.0)
    assert rl.allow(now=100.0) is True
    assert rl.allow(now=110.0) is True
    assert rl.allow(now=120.0) is False
    assert rl.allow(now=161.0) is True
