"""Centralized outbound HTTP destination policy and bounded fetching helpers."""
from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse

import httpx


class OutboundPolicyError(ValueError):
    """Raised when a configured outbound URL violates the trust policy."""


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_outbound_url(
    url: str,
    *,
    require_https: bool = True,
    allow_hosts: set[str] | None = None,
    resolve_dns: bool = True,
) -> str:
    """Validate an outbound URL against SSRF and scheme rules."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise OutboundPolicyError("URL is empty.")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if require_https and scheme != "https":
        raise OutboundPolicyError("Only HTTPS outbound URLs are permitted.")
    if not require_https and scheme not in ("https", "http"):
        raise OutboundPolicyError("Only HTTP(S) outbound URLs are permitted.")
    if parsed.username or parsed.password:
        raise OutboundPolicyError("Embedded credentials in URLs are not permitted.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise OutboundPolicyError("URL host is missing.")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise OutboundPolicyError("Loopback and local hostnames are not permitted.")
    if allow_hosts is not None:
        normalized_allow = {h.lower().rstrip(".") for h in allow_hosts}
        if host not in normalized_allow and not any(host.endswith(f".{h}") for h in normalized_allow):
            raise OutboundPolicyError(f"Host '{host}' is not in the approved list.")

    # Direct IP literal check
    ip_literal: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise OutboundPolicyError("Private or loopback IP destinations are not permitted.")
        return cleaned

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise OutboundPolicyError(f"Host resolution failed ({type(exc).__name__}).") from exc
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            addr_str = sockaddr[0]
            try:
                ip_obj = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if _is_disallowed_ip(ip_obj):
                raise OutboundPolicyError("Destination resolves to a non-public IP address.")
    return cleaned


def url_host_label(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
        return parsed.hostname or None
    except Exception:
        return None


def safe_error_label(exc: BaseException | str, secrets: tuple[str, ...] = ()) -> str:
    """Return a concise, secret-safe error category string."""
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connection_error"
    if isinstance(exc, OutboundPolicyError):
        return f"policy_rejected: {exc}"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, BaseException):
        msg = f"{type(exc).__name__}"
        return msg
    text = str(exc)
    for sec in secrets:
        if sec:
            text = text.replace(sec, "[REDACTED]")
    return text[:160]


async def read_limited_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_bytes: int = 65536,
    max_redirects: int = 3,
    require_https: bool = True,
    resolve_dns: bool = True,
) -> tuple[int, str]:
    """Fetch a URL with validated redirects and a strict byte limit."""
    current = validate_outbound_url(url, require_https=require_https, resolve_dns=resolve_dns)
    for _ in range(max_redirects + 1):
        async with client.stream("GET", current, headers=headers, follow_redirects=False) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location")
                if not loc:
                    return resp.status_code, ""
                next_url = str(resp.url.join(loc))
                current = validate_outbound_url(next_url, require_https=require_https, resolve_dns=resolve_dns)
                continue
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                if not chunk:
                    continue
                remaining = max_bytes - total
                if remaining <= 0:
                    break
                chunks.append(chunk[:remaining])
                total += min(len(chunk), remaining)
                if total >= max_bytes:
                    break
            data = b"".join(chunks)
            encoding = resp.encoding or "utf-8"
            return resp.status_code, data.decode(encoding, errors="replace")
    raise OutboundPolicyError("Too many redirects.")
