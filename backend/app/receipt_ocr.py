"""Optional multimodal Vision OCR for Swedish fuel pump displays, receipts, app screenshots, and dashboards."""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
import time
from collections import deque
from threading import Lock
from typing import Any

import httpx

from .config import Settings
from .models import FUEL_TYPES
from .net import OutboundPolicyError, safe_error_label, validate_outbound_url

ALLOWED_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
GEMINI_HOST = "generativelanguage.googleapis.com"
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"

ALLOWED_BRANDS = (
    "Circle K",
    "OKQ8",
    "Preem",
    "St1",
    "INGO",
    "Tanka",
    "Qstar",
    "Din-X",
    "PS Energi",
    "Gulf",
)

ALLOWED_SOURCES = frozenset({"pump_display", "receipt", "app_screenshot", "dashboard", "unknown"})
ALLOWED_CONFIDENCE = frozenset({"high", "medium", "low"})

FUEL_ALIASES: dict[str, str] = {
    "bensin_95": "bensin_95",
    "95": "bensin_95",
    "e10": "bensin_95",
    "bensin 95": "bensin_95",
    "petrol 95": "bensin_95",
    "miles 95": "bensin_95",
    "goeasy 95": "bensin_95",
    "bensin_98": "bensin_98",
    "98": "bensin_98",
    "bensin 98": "bensin_98",
    "petrol 98": "bensin_98",
    "v-power": "bensin_98",
    "miles plus 98": "bensin_98",
    "miles+ 98": "bensin_98",
    "diesel": "diesel",
    "b7": "diesel",
    "diesel b7": "diesel",
    "evolution diesel": "diesel",
    "miles diesel": "diesel",
    "e85": "e85",
    "etanol": "e85",
    "ethanol": "e85",
    "hvo100": "hvo100",
    "hvo": "hvo100",
    "hvo 100": "hvo100",
}

SCAN_PROMPT = """You are extracting structured refueling data from 1 or 2 user-supplied photos taken in Sweden.
Typical photos include:
- A fuel pump LCD/7-segment display showing total SEK, litres, and price per litre (kr/l).
- A printed Swedish fuel receipt or a screenshot from a fuel app (INGO, St1, Preem, Circle K, OKQ8, Tanka, Qstar, Din-X).
- A car dashboard / instrument cluster showing the odometer reading.

Return ONLY valid JSON matching this exact schema (use null for any field not clearly visible — NEVER guess or invent numbers):
{
  "filled_at": "YYYY-MM-DDTHH:MM" or null,
  "station_name": string or null,
  "brand": "Circle K" | "OKQ8" | "Preem" | "St1" | "INGO" | "Tanka" | "Qstar" | "Din-X" | "PS Energi" | "Gulf" | null,
  "fuel_type": "bensin_95" | "bensin_98" | "diesel" | "e85" | "hvo100" | null,
  "odometer_km": number or null,
  "litres": number or null,
  "pump_price_sek": number or null,
  "discount_sek": number or null,
  "effective_price_sek": number or null,
  "total_paid_sek": number or null,
  "detected_sources": array of "pump_display" | "receipt" | "app_screenshot" | "dashboard" | "unknown",
  "confidence": "high" | "medium" | "low",
  "warnings": array of short strings
}

Rules:
1. Swedish numbers may use comma as decimal separator (e.g. "38,62 L" -> 38.62, "18,19 kr/l" -> 18.19, "1 234,50 kr" -> 1234.50). Always output plain JSON numbers with dot decimals.
2. Fuel type mapping: 95 / E10 / Miles 95 / Bensin 95 -> "bensin_95"; 98 / V-Power / Miles+ 98 -> "bensin_98"; Diesel / B7 / Evolution Diesel -> "diesel"; E85 / Etanol -> "e85"; HVO / HVO100 -> "hvo100".
3. ODOMETER: ONLY extract the vehicle's total lifetime odometer ("ODO" or total km, typically 4-7 digits). Explicitly IGNORE trip meters (TRIP, TRIP A, TRIP B, usually smaller or with a decimal), remaining range (km to empty / pump icon), speed (km/h), average consumption, temperature, and clock. If the odometer is ambiguous, blurry, or obscured by glare, set odometer_km to null and add a warning explaining why. If the display uses miles (mi), convert to km? No — set odometer_km to null and warn that it appears to be in miles.
4. Prices: pump_price_sek is the undiscounted pump price per litre if shown. effective_price_sek is the final price per litre actually paid (after discount if shown). discount_sek is the total SEK discount saved on the fill-up if explicitly shown (otherwise null). total_paid_sek is the final total amount charged in SEK (ignore VAT/MOMS lines, subtotal, and pre-authorization/reservation holds like 1500 SEK if a final receipt total is shown).
5. Combine information across all supplied images (e.g. pump/receipt photo + dashboard odometer photo).
6. Keep warnings concise (max 4 short sentences) and only flag real ambiguity, glare, cut-off digits, or missing labels.
7. filled_at must be local Swedish date/time in "YYYY-MM-DDTHH:MM" format if a date is visible (if date is visible without time, use "12:00"). Do not invent today's date if no date is visible.
"""


class OcrError(RuntimeError):
    """Raised when OCR extraction fails safely without exposing secrets."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class _RateLimiter:
    """Simple in-memory sliding-window limiter for OCR requests."""

    def __init__(self, max_calls: int = 10, window_s: float = 60.0):
        self.max_calls = max_calls
        self.window_s = window_s
        self._hits: deque[float] = deque()
        self._lock = Lock()

    def allow(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            cutoff = ts - self.window_s
            while self._hits and self._hits[0] <= cutoff:
                self._hits.popleft()
            if len(self._hits) >= self.max_calls:
                return False
            self._hits.append(ts)
            return True


_ocr_rate_limiter = _RateLimiter(max_calls=12, window_s=60.0)


def check_ocr_rate_limit(now: float | None = None) -> bool:
    return _ocr_rate_limiter.allow(now=now)


def get_ocr_status(cfg: Settings) -> dict[str, Any]:
    provider = (cfg.ocr_provider or "gemini").strip().lower()
    if provider not in ("gemini", "openai"):
        provider = "gemini"
    api_key = (cfg.ocr_api_key or "").strip()
    base_url = (cfg.ocr_base_url or "").strip()
    # Allow self-hosted OpenAI-compatible endpoints without an API key only if base_url is explicitly set
    enabled = bool(api_key) or (provider == "openai" and bool(base_url))
    model = (cfg.ocr_model or "gemini-3.5-flash-lite").strip() if enabled else None
    return {
        "enabled": enabled,
        "provider": provider if enabled else None,
        "model": model,
        "max_images": max(1, min(int(cfg.ocr_max_images or 2), 4)),
        "max_image_mb": round((cfg.ocr_max_image_bytes or (4 * 1024 * 1024)) / (1024 * 1024), 1),
    }


def _has_valid_magic_bytes(raw: bytes, mime_type: str) -> bool:
    if mime_type == "image/jpeg":
        return raw.startswith(b"\xff\xd8\xff")
    if mime_type == "image/png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if mime_type == "image/webp":
        return len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def decode_and_validate_images(
    items: list[tuple[str, str]],
    *,
    max_images: int = 2,
    max_image_bytes: int = 4 * 1024 * 1024,
) -> list[tuple[str, str]]:
    """Validate base64-encoded images and return normalized (base64_str, mime_type) pairs."""
    if not items:
        raise ValueError("Upload at least one image to scan.")
    if len(items) > max_images:
        raise ValueError(f"You can scan at most {max_images} images at once.")

    validated: list[tuple[str, str]] = []
    for idx, (data_b64, mime_type) in enumerate(items, start=1):
        mime = (mime_type or "").split(";", 1)[0].strip().lower()
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime not in ALLOWED_MIME_TYPES:
            raise ValueError(f"Image {idx} has unsupported type '{mime or 'unknown'}'. Use JPEG, PNG, or WebP.")

        b64 = (data_b64 or "").strip()
        if b64.startswith("data:") and "," in b64:
            b64 = b64.split(",", 1)[1].strip()
        # Reject absurd strings before decoding
        max_b64_len = ((max_image_bytes + 2) // 3) * 4 + 16
        if not b64 or len(b64) > max_b64_len:
            raise ValueError(f"Image {idx} exceeds the {max_image_bytes // (1024 * 1024)} MB size limit.")
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"Image {idx} is not valid base64 image data.") from exc
        if not raw or len(raw) > max_image_bytes:
            raise ValueError(f"Image {idx} exceeds the {max_image_bytes // (1024 * 1024)} MB size limit.")
        if not _has_valid_magic_bytes(raw, mime):
            raise ValueError(f"Image {idx} contents do not match declared type '{mime}'.")

        validated.append((base64.b64encode(raw).decode("ascii"), mime))
    return validated


def _parse_json_object(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.I)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not match:
            raise OcrError("OCR model did not return valid JSON.", status_code=502)
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise OcrError("OCR model returned malformed JSON.", status_code=502) from exc
    if not isinstance(parsed, dict):
        raise OcrError("OCR model returned an unexpected payload shape.", status_code=502)
    return parsed


def _to_float(val: Any, min_val: float, max_val: float, *, inclusive_min: bool = False) -> float | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    if isinstance(val, str):
        s = val.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
        s = re.sub(r"[^\d.\-]", "", s)
        if not s:
            return None
        try:
            num = float(s)
        except ValueError:
            return None
    elif isinstance(val, (int, float)):
        num = float(val)
    else:
        return None
    if not math.isfinite(num):
        return None
    if inclusive_min:
        if num < min_val or num > max_val:
            return None
    else:
        if num <= min_val or num > max_val:
            return None
    return num


def _normalize_brand(raw: Any) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    low = raw.strip().lower()
    for brand in ALLOWED_BRANDS:
        if brand.lower() in low:
            return brand
    if "circle" in low:
        return "Circle K"
    if "ok q8" in low:
        return "OKQ8"
    if "dinx" in low or "din x" in low:
        return "Din-X"
    return ""


def _normalize_fuel(raw: Any) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    low = re.sub(r"\s+", " ", raw.strip().lower())
    mapped = FUEL_ALIASES.get(low)
    if mapped:
        return mapped
    for alias, target in FUEL_ALIASES.items():
        if alias in low:
            return target
    if low in FUEL_TYPES:
        return low
    return None


def _normalize_filled_at(raw: Any) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip()
    m = re.match(r"^(20\d{2})[.\-/](\d{2})[.\-/](\d{2})(?:[T\s]+(\d{2}):(\d{2}))?", s)
    if not m:
        return ""
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hour, minute = int(m.group(4) or 12), int(m.group(5) or 0)
    if not (1 <= month <= 12 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59):
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}"


def reconcile_ocr_result(
    raw: dict[str, Any],
    *,
    latest_odometer_km: float | None = None,
) -> dict[str, Any]:
    """Sanitize LLM output and reconcile litres/price/total and odometer sanity."""
    warnings: list[str] = []
    raw_warnings = raw.get("warnings")
    if isinstance(raw_warnings, list):
        for w in raw_warnings[:6]:
            if isinstance(w, str) and w.strip():
                warnings.append(w.strip()[:200])

    filled_at = _normalize_filled_at(raw.get("filled_at"))
    brand = _normalize_brand(raw.get("brand") or raw.get("station_name"))
    station_name = str(raw.get("station_name") or "").strip()[:120]
    if not station_name and brand:
        station_name = brand

    fuel_type = _normalize_fuel(raw.get("fuel_type"))
    odo = _to_float(raw.get("odometer_km"), 0.0, 2_000_000.0, inclusive_min=True)
    odometer_km = round(odo, 0) if odo is not None else None
    litres = _to_float(raw.get("litres"), 0.0, 300.0)
    pump_price = _to_float(raw.get("pump_price_sek"), 5.0, 60.0)
    discount = _to_float(raw.get("discount_sek"), 0.0, 1000.0, inclusive_min=True)
    eff_price = _to_float(raw.get("effective_price_sek"), 5.0, 60.0)
    total_paid = _to_float(raw.get("total_paid_sek"), 0.0, 10_000.0)

    if litres is not None:
        litres = round(litres, 2)
    if pump_price is not None:
        pump_price = round(pump_price, 3)
    if discount is not None:
        discount = round(discount, 2)
    if eff_price is not None:
        eff_price = round(eff_price, 3)
    if total_paid is not None:
        total_paid = round(total_paid, 2)

    # Default effective price to pump price if no discount is present
    if eff_price is None and pump_price is not None:
        if discount and litres:
            eff_price = round(max(5.01, pump_price - (discount / litres)), 3)
        else:
            eff_price = pump_price

    # Reconcile 2-of-3 math (never silently reject — surface warnings for user review)
    if litres is not None and eff_price is not None and total_paid is not None:
        expected_total = litres * eff_price
        tolerance = max(1.5, total_paid * 0.01)
        if abs(expected_total - total_paid) > tolerance:
            warnings.append(
                f"Check math: {litres:.2f} L × {eff_price:.2f} kr/l = {expected_total:.2f} SEK "
                f"(read total {total_paid:.2f} SEK)."
            )
    elif litres is not None and eff_price is not None and total_paid is None:
        total_paid = round(litres * eff_price, 2)
    elif litres is not None and total_paid is not None and eff_price is None:
        calc_p = total_paid / litres
        if 5.0 < calc_p < 60.0:
            eff_price = round(calc_p, 3)
    elif eff_price is not None and total_paid is not None and litres is None:
        calc_l = total_paid / eff_price
        if 0.0 < calc_l <= 300.0:
            litres = round(calc_l, 2)

    if odometer_km is not None and latest_odometer_km is not None and latest_odometer_km > 0:
        if odometer_km < latest_odometer_km:
            warnings.append(
                f"Read odometer ({int(odometer_km)} km) is lower than your latest logged reading "
                f"({int(latest_odometer_km)} km) — verify it isn't a trip meter."
            )

    sources: list[str] = []
    if isinstance(raw.get("detected_sources"), list):
        for s in raw["detected_sources"][:4]:
            if isinstance(s, str) and s.strip().lower() in ALLOWED_SOURCES:
                val = s.strip().lower()
                if val not in sources:
                    sources.append(val)

    conf = str(raw.get("confidence") or "medium").strip().lower()
    if conf not in ALLOWED_CONFIDENCE:
        conf = "medium"

    # Deduplicate warnings while preserving order
    dedup_warnings = list(dict.fromkeys(warnings))[:6]

    return {
        "filled_at": filled_at,
        "station_name": station_name,
        "brand": brand,
        "fuel_type": fuel_type,
        "odometer_km": odometer_km,
        "litres": litres,
        "pump_price_sek": pump_price,
        "discount_sek": discount if discount is not None else 0.0,
        "effective_price_sek": eff_price,
        "total_paid_sek": total_paid,
        "detected_sources": sources,
        "confidence": conf,
        "warnings": dedup_warnings,
    }


async def _call_gemini(
    images: list[tuple[str, str]],
    *,
    api_key: str,
    model: str,
    fallback_model: str | None,
    strict_outbound: bool,
    timeout_s: float = 25.0,
) -> tuple[dict[str, Any], str]:
    models_to_try = [model]
    if fallback_model and fallback_model != model:
        models_to_try.append(fallback_model)

    parts: list[dict[str, Any]] = [{"text": SCAN_PROMPT}]
    for b64, mime in images:
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})

    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    last_error = "Gemini OCR request failed."
    last_status = 502
    async with httpx.AsyncClient(timeout=timeout_s) as client:
        for idx, m in enumerate(models_to_try):
            safe_model = re.sub(r"[^a-zA-Z0-9._\-]", "", m)
            if not safe_model:
                raise OcrError("Invalid OCR model name configured.", status_code=500)
            url = f"https://{GEMINI_HOST}/v1beta/models/{safe_model}:generateContent"
            if strict_outbound:
                validate_outbound_url(url, require_https=True, allow_hosts={GEMINI_HOST})
            try:
                resp = await client.post(url, json=body, headers=headers, follow_redirects=False)
            except (httpx.TimeoutException, httpx.ConnectError, httpx.HTTPError) as exc:
                last_error = f"Gemini request failed ({safe_error_label(exc, secrets=(api_key,))})."
                last_status = 504 if isinstance(exc, httpx.TimeoutException) else 502
                if idx + 1 < len(models_to_try):
                    continue
                raise OcrError(last_error, status_code=last_status) from exc

            if resp.status_code in (429, 503, 504) and idx + 1 < len(models_to_try):
                last_error = f"Gemini temporarily busy (HTTP {resp.status_code})."
                last_status = resp.status_code
                continue
            if resp.status_code == 429:
                raise OcrError("Gemini free-tier rate limit reached. Try again in a minute.", status_code=429)
            if resp.status_code in (401, 403):
                raise OcrError("Gemini API key was rejected. Check GEMINI_API_KEY configuration.", status_code=502)
            if resp.status_code >= 400:
                raise OcrError(f"Gemini OCR returned HTTP {resp.status_code}.", status_code=502)

            try:
                payload = resp.json()
                text = payload["candidates"][0]["content"]["parts"][0]["text"]
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise OcrError("Gemini returned an empty or blocked response.", status_code=502) from exc

            return _parse_json_object(text), safe_model

    raise OcrError(last_error, status_code=last_status)


async def _call_openai_compatible(
    images: list[tuple[str, str]],
    *,
    api_key: str,
    model: str,
    base_url: str,
    strict_outbound: bool,
    timeout_s: float = 30.0,
) -> tuple[dict[str, Any], str]:
    root = (base_url or OPENAI_DEFAULT_BASE_URL).rstrip("/")
    url = f"{root}/chat/completions"
    if strict_outbound:
        validate_outbound_url(url, require_https=True)

    content: list[dict[str, Any]] = [{"type": "text", "text": SCAN_PROMPT}]
    for b64, mime in images:
        content.append({
            "type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"},
        })

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    body = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "user", "content": content}],
    }
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.post(url, json=body, headers=headers, follow_redirects=False)
    except OutboundPolicyError:
        raise
    except (httpx.TimeoutException, httpx.ConnectError, httpx.HTTPError) as exc:
        raise OcrError(
            f"OCR request failed ({safe_error_label(exc, secrets=(api_key,))}).",
            status_code=504 if isinstance(exc, httpx.TimeoutException) else 502,
        ) from exc

    if resp.status_code == 429:
        raise OcrError("OCR API rate limit reached. Try again shortly.", status_code=429)
    if resp.status_code in (401, 403):
        raise OcrError("OCR API key was rejected.", status_code=502)
    if resp.status_code >= 400:
        raise OcrError(f"OCR provider returned HTTP {resp.status_code}.", status_code=502)

    try:
        payload = resp.json()
        text = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise OcrError("OCR provider returned an empty response.", status_code=502) from exc

    return _parse_json_object(text), model


async def scan_fuel_images(
    images: list[tuple[str, str]],
    cfg: Settings,
    *,
    latest_odometer_km: float | None = None,
) -> dict[str, Any]:
    """Send validated in-memory images to the configured Vision LLM and reconcile output."""
    status = get_ocr_status(cfg)
    if not status["enabled"]:
        raise OcrError(
            "Photo OCR is not configured. Set GEMINI_API_KEY (or FUEL_OCR_API_KEY) to enable it.",
            status_code=503,
        )

    validated = decode_and_validate_images(
        images,
        max_images=status["max_images"],
        max_image_bytes=int(cfg.ocr_max_image_bytes or (4 * 1024 * 1024)),
    )

    provider = status["provider"]
    model = (cfg.ocr_model or "gemini-3.5-flash-lite").strip()
    fallback_model = (cfg.ocr_fallback_model or "").strip() or None
    api_key = (cfg.ocr_api_key or "").strip()

    t0 = time.monotonic()
    if provider == "openai":
        parsed, used_model = await _call_openai_compatible(
            validated,
            api_key=api_key,
            model=model,
            base_url=cfg.ocr_base_url,
            strict_outbound=cfg.strict_outbound_urls,
        )
    else:
        parsed, used_model = await _call_gemini(
            validated,
            api_key=api_key,
            model=model,
            fallback_model=fallback_model,
            strict_outbound=cfg.strict_outbound_urls,
        )

    elapsed_ms = int((time.monotonic() - t0) * 1000)
    result = reconcile_ocr_result(parsed, latest_odometer_km=latest_odometer_km)
    result["provider"] = provider
    result["model_used"] = used_model
    result["images_scanned"] = len(validated)
    result["elapsed_ms"] = elapsed_ms
    return result
