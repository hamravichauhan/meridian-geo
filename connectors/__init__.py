"""
Meridian — Shared Connector Cache (SQLite api_cache) & Formatting Helpers.
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import requests

import config as _cfg
from db import get_db_connection, init_db, safe_http_request, utc_now_iso


def make_cache_key(provider: str, params: Dict[str, Any]) -> str:
    canonical = json.dumps({"provider": provider, "params": params}, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:40]


def cache_get(cache_key: str, db_path: str = "") -> Optional[Tuple[Any, str]]:
    """Returns (parsed_payload, source_url) if an unexpired entry exists in api_cache."""
    init_db(db_path)
    now_iso = utc_now_iso()
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT payload_json, source_url, expires_at FROM api_cache WHERE cache_key = ? LIMIT 1",
            (cache_key,),
        ).fetchone()
        if not row:
            return None
        if str(row["expires_at"]) <= now_iso:
            return None
        return json.loads(str(row["payload_json"])), str(row["source_url"])
    except Exception:
        return None
    finally:
        conn.close()


def cache_set(
    cache_key: str,
    provider: str,
    payload: Any,
    source_url: str,
    *,
    ttl_hours: int = 24,
    db_path: str = "",
) -> None:
    init_db(db_path)
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    exp_iso = (now_dt + timedelta(hours=max(1, int(ttl_hours)))).isoformat()
    conn = get_db_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO api_cache (cache_key, provider, payload_json, source_url, fetched_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(cache_key) DO UPDATE SET
                payload_json = excluded.payload_json,
                source_url = excluded.source_url,
                fetched_at = excluded.fetched_at,
                expires_at = excluded.expires_at
            """,
            (cache_key, provider, json.dumps(payload), source_url, now_iso, exp_iso),
        )
        conn.commit()
    finally:
        conn.close()


def fetch_json_cached(
    provider: str,
    url: str,
    params_key: Dict[str, Any],
    *,
    ttl_hours: int = 24,
    timeout: int = 12,
    max_bytes: int = 4 * 1024 * 1024,
    db_path: str = "",
) -> Optional[Any]:
    """Fetches JSON behind the SSRF guard with SQLite api_cache."""
    key = make_cache_key(provider, params_key)
    cached = cache_get(key, db_path=db_path)
    if cached is not None:
        return cached[0]

    try:
        resp = safe_http_request(
            requests.get,
            url,
            max_redirects=3,
            max_bytes=max_bytes,
            headers={"User-Agent": _cfg.USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        cache_set(key, provider, data, url, ttl_hours=ttl_hours, db_path=db_path)
        return data
    except Exception:
        return None


def format_usd(val: float) -> str:
    abs_v = abs(val)
    sign = "-" if val < 0 else ""
    if abs_v >= 1e12:
        return f"{sign}${abs_v / 1e12:.2f}T"
    if abs_v >= 1e9:
        return f"{sign}${abs_v / 1e9:.1f}B"
    if abs_v >= 1e6:
        return f"{sign}${abs_v / 1e6:.1f}M"
    return f"{sign}${abs_v:,.0f}"


def format_pct(val: float) -> str:
    return f"{val:.1f}%"
