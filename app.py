"""
Meridian — FastAPI + Jinja2 Web Platform (ExtrovertNerd Editorial System).

Guardrails enforced:
1. Non-blocking startup on HF: FastAPI boots immediately in deterministic fallback mode
   and serves `/health` while `MeridianWorker` & `Qwen2.5-3B` load asynchronously.
2. Subscriber privacy: `watch_subscriptions.destination` is never exposed in any public
   route, API payload, template, or log.
3. Fast charts: Slim `echarts.common.min.js` loaded with `defer`, synced to Light/Dark CSS tokens.
4. Security: Auto-escaped Jinja2 HTML, safe CSP headers, sliding-window rate limits on POSTs,
   and DNS-pinned SSRF guard on URL Watcher.
"""

import csv
import html as _html
import inspect
import io
import json
import os
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Any, Deque, Dict, List, Optional, Set

# Must be set before importing gradio/spaces on Hugging Face Spaces
os.environ.setdefault("GRADIO_SSR_MODE", "false")

try:
    import spaces  # type: ignore[import-not-found]
except ImportError:
    class _LocalSpacesShim:
        @staticmethod
        def GPU(fn=None, **_kwargs):
            return fn if fn is not None else (lambda f: f)

    spaces = _LocalSpacesShim()

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import ai_analyst
import config as _cfg
import db
import deep_analysis
import facts as _facts_mod
import hf_sync
import hubs
import tools
import visuals
import watcher
import worker as _worker_mod

# Deduplicated silent on-visit auto-enrichment tracker
_AUTO_ENRICH_LOCK = threading.Lock()
_AUTO_ENRICH_INFLIGHT: Set[int] = set()

# Lightweight in-process TTL cache for read-heavy computed payloads (bypassed in MERIDIAN_TESTING=1)
_MEM_CACHE_LOCK = threading.Lock()
_MEM_CACHE: Dict[str, Any] = {}


def _mem_cached(key: str, ttl_sec: float, builder):
    if os.getenv("MERIDIAN_TESTING", "").strip() == "1":
        return builder()
    now = time.monotonic()
    with _MEM_CACHE_LOCK:
        hit = _MEM_CACHE.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]
    val = builder()
    with _MEM_CACHE_LOCK:
        if len(_MEM_CACHE) > 256:
            expired = [k for k, v in _MEM_CACHE.items() if v[0] <= now]
            for k in expired:
                _MEM_CACHE.pop(k, None)
            if len(_MEM_CACHE) > 256:
                _MEM_CACHE.clear()
        _MEM_CACHE[key] = (now + ttl_sec, val)
    return val


def _public_base_url(request: Request) -> str:
    env_base = os.getenv("MERIDIAN_PUBLIC_URL", "").strip().rstrip("/")
    if env_base:
        return env_base
    fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if fwd_host:
        fwd_proto = (request.headers.get("x-forwarded-proto") or "https").split(",")[0].strip()
        return f"{fwd_proto}://{fwd_host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _bg_enrich_dossier(dossier_id: int, needs_facts: bool, needs_deep: bool) -> None:
    """Silently completes facts/charts and deep analysis on first visit without blocking render."""
    with _AUTO_ENRICH_LOCK:
        if dossier_id in _AUTO_ENRICH_INFLIGHT:
            return
        _AUTO_ENRICH_INFLIGHT.add(dossier_id)
    try:
        if needs_facts:
            try:
                _facts_mod.enrich_dossier_facts_and_charts(dossier_id)
            except Exception:
                pass
        if needs_deep:
            try:
                deep_analysis.generate_deep_analysis(dossier_id, fetch_full_text=True, allow_llm=False)
            except Exception:
                pass
    finally:
        with _AUTO_ENRICH_LOCK:
            _AUTO_ENRICH_INFLIGHT.discard(dossier_id)

# ---------------------------------------------------------------------------
# Sliding-Window Rate Limiter & Anti-Scraping Shield
# ---------------------------------------------------------------------------
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: Dict[str, Deque[float]] = defaultdict(deque)
_BANNED_IPS: Dict[str, float] = {}


def _is_ip_banned(client_ip: str) -> bool:
    if not client_ip or client_ip == "unknown":
        return False
    now = time.monotonic()
    with _RATE_LOCK:
        exp = _BANNED_IPS.get(client_ip)
        if exp is None:
            return False
        if exp <= now:
            _BANNED_IPS.pop(client_ip, None)
            return False
        return True


def _ban_ip(client_ip: str, duration_sec: float = 3600.0) -> None:
    if not client_ip or client_ip == "unknown":
        return
    with _RATE_LOCK:
        if len(_BANNED_IPS) > 4000:
            _BANNED_IPS.clear()
        _BANNED_IPS[client_ip] = time.monotonic() + duration_sec

_PROBE_PATH_PARTS = (
    "/.env",
    "/.git",
    "/.aws",
    "/wp-admin",
    "/wp-login",
    "/wp-content",
    "/xmlrpc.php",
    "/phpmyadmin",
    "/config.php",
    "/cgi-bin/",
    "..",
    "%2e%2e",
)

_WAF_ATTACK_PATTERNS = (
    "<script",
    "%3cscript",
    "javascript:",
    "union select",
    "union%20select",
    "information_schema",
    "sleep(",
    "benchmark(",
    "/etc/passwd",
    "cmd.exe",
    "${jndi:",
    "base64_decode(",
    "../",
    "..\\",
)

_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "OPTIONS"})
_MAX_POST_BYTES = 65536
_MAX_QUERY_LEN = 512

_ALLOW_BOT_SUBSTRS = (
    "googlebot",
    "google-inspectiontool",
    "google-site-verification",
    "googleother",
    "apis-google",
    "feedfetcher-google",
    "google-read-aloud",
    "storebot-google",
    "adsbot-google",
    "bingbot",
    "duckduckbot",
    "applebot",
    "whatsapp",
    "telegrambot",
    "twitterbot",
    "linkedinbot",
    "slackbot",
    "discordbot",
    "facebookexternalhit",
)

_BLOCK_SCRAPER_SUBSTRS = (
    "gptbot",
    "chatgpt-user",
    "ccbot",
    "bytespider",
    "claudebot",
    "anthropic-ai",
    "perplexitybot",
    "amazonbot",
    "meta-externalagent",
    "google-extended",
    "scrapy",
    "headlesschrome",
    "phantomjs",
    "selenium",
    "playwright",
    "puppeteer",
    "python-requests",
    "python-urllib",
    "aiohttp",
    "go-http-client",
    "wget/",
    "libwww-perl",
    "ahrefsbot",
    "semrushbot",
    "mj12bot",
    "dotbot",
    "dataforseobot",
)


def _real_client_ip(request: Request) -> str:
    real_ip = (request.headers.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip[:64]
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff[:64]
    return request.client.host if request.client else "unknown"


def is_blocked_scraper_ua(user_agent: str) -> bool:
    ua = str(user_agent or "").strip().lower()
    if not ua:
        return False
    if any(ok in ua for ok in _ALLOW_BOT_SUBSTRS):
        return False
    return any(bad in ua for bad in _BLOCK_SCRAPER_SUBSTRS)


def is_vulnerability_probe_path(path: str) -> bool:
    p = str(path or "").lower()
    return any(part in p for part in _PROBE_PATH_PARTS)


def is_waf_attack_payload(path: str, query: str) -> bool:
    blob = f"{path}?{query}".lower()
    return any(pat in blob for pat in _WAF_ATTACK_PATTERNS)


def _check_rate_limit(
    client_ip: str,
    limit_per_hour: int = _cfg.WATCH_POST_RATE_LIMIT_PER_HOUR,
    window_sec: float = 3600.0,
) -> bool:
    now = time.monotonic()
    cutoff = now - window_sec
    with _RATE_LOCK:
        dq = _RATE_BUCKETS[client_ip]
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= limit_per_hour:
            return False
        dq.append(now)
        return True


def reset_rate_limits() -> None:
    with _RATE_LOCK:
        _RATE_BUCKETS.clear()
        _BANNED_IPS.clear()


# ---------------------------------------------------------------------------
# App Lifecycle (Guardrail #1: Non-Blocking Startup)
# ---------------------------------------------------------------------------
_WORKER = _worker_mod.MeridianWorker()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    is_test = os.getenv("MERIDIAN_TESTING", "").strip() == "1"
    if not is_test:
        try:
            hf_sync.restore_db_from_hf(only_if_missing=True)
        except Exception:
            pass
    db.init_db()
    disable_worker = (
        os.getenv("MERIDIAN_DISABLE_WORKER", "").strip() == "1"
        or is_test
    )
    if not disable_worker:
        _WORKER.start(run_loop=True)
    yield
    _WORKER.stop(timeout=2.0)


app = FastAPI(title="Meridian Geopolitical Intelligence", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=500)

static_dir = os.path.join(_cfg.BASE_DIR, "static")
templates_dir = os.path.join(_cfg.BASE_DIR, "templates")
if os.path.isdir(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")
templates = Jinja2Templates(directory=templates_dir)
templates.env.globals["cf_analytics_token"] = (
    "" if os.getenv("MERIDIAN_TESTING", "").strip() == "1" else _cfg.CF_ANALYTICS_TOKEN
)


# ---------------------------------------------------------------------------
# Security Headers & Safe CSP Middleware
# ---------------------------------------------------------------------------
@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    method = request.method.upper()
    if method not in _ALLOWED_METHODS:
        return PlainTextResponse("Method not allowed", status_code=405)

    path = request.url.path or "/"
    query_str = request.url.query or ""
    if len(query_str) > _MAX_QUERY_LEN:
        return PlainTextResponse("Query string too long", status_code=414)

    if is_vulnerability_probe_path(path):
        return PlainTextResponse("Not found", status_code=404)

    if is_waf_attack_payload(path, query_str):
        return PlainTextResponse("Blocked by security policy.", status_code=403)

    is_health = path in ("/health", "/api/v1/health")
    is_testing = os.getenv("MERIDIAN_TESTING", "").strip() == "1"
    cip_global = _real_client_ip(request)
    if path.startswith("/_internal/"):
        if not is_testing:
            _ban_ip(cip_global, 3600.0)
        return PlainTextResponse("Forbidden", status_code=403)

    if not is_health and not is_testing and _is_ip_banned(cip_global):
        return PlainTextResponse("Access temporarily restricted.", status_code=403)

    if method == "POST":
        cl_raw = request.headers.get("content-length") or ""
        try:
            if cl_raw and int(cl_raw) > _MAX_POST_BYTES:
                return PlainTextResponse("Payload too large", status_code=413)
        except ValueError:
            return PlainTextResponse("Invalid content-length", status_code=400)

    is_public_seo = path in ("/robots.txt", "/sitemap.xml", "/sitemap-v2.xml", "/googlef2c100309c10b322.html")
    ua = request.headers.get("user-agent") or ""
    if not is_health and not is_public_seo and is_blocked_scraper_ua(ua):
        return PlainTextResponse("Automated scraping is not permitted.", status_code=403)

    # Same-origin API harvest guard + per-IP rate limit on origin too (blocks HF-origin bypass)
    if path.startswith("/api/v1/") and not is_health and not is_testing:
        if not path.startswith("/api/v1/charts/"):
            fetch_site = (request.headers.get("sec-fetch-site") or "").lower()
            referer = request.headers.get("referer") or ""
            pub_base = _public_base_url(request)
            req_base = str(request.base_url).rstrip("/")
            same_ref = (
                referer.startswith(pub_base + "/")
                or referer == pub_base
                or referer.startswith(req_base + "/")
                or referer == req_base
            )
            if fetch_site != "same-origin" and not same_ref:
                return JSONResponse(
                    {"detail": "Direct API harvesting is not permitted."},
                    status_code=403,
                )
        cip = _real_client_ip(request)
        if not _check_rate_limit(f"api60:{cip}", limit_per_hour=60, window_sec=60.0):
            return JSONResponse(
                {"detail": "Rate limit exceeded. Please slow down."},
                status_code=429,
                headers={"Retry-After": "60"},
            )

    response = await call_next(request)
    is_embed = path.startswith("/embed/")
    in_hf_space = bool((os.getenv("SPACE_ID") or "").strip())
    if is_embed:
        frame_anc = "*"
    elif in_hf_space:
        frame_anc = "'self' https://huggingface.co https://*.hf.space"
    else:
        frame_anc = "'none'"
    csp = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://static.cloudflareinsights.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data:; "
        "connect-src 'self' https://cloudflareinsights.com; "
        f"frame-ancestors {frame_anc};"
    )
    response.headers["Content-Security-Policy"] = csp
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
    if not is_embed:
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    # Prevent search engines from indexing raw HF Space origin if accessed directly
    raw_host = (request.headers.get("host") or "").lower()
    fwd_host = (request.headers.get("x-forwarded-host") or "").lower()
    if raw_host.endswith(".hf.space") and not fwd_host:
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not is_embed and not in_hf_space:
        response.headers["X-Frame-Options"] = "DENY"
    if path.startswith("/static/") and response.status_code == 200:
        response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
    return response


# ---------------------------------------------------------------------------
# Internal Read Helpers
# ---------------------------------------------------------------------------
def _safe_json_loads(raw: Any, default: Any) -> Any:
    try:
        val = json.loads(str(raw or ""))
        return val if isinstance(val, type(default)) else default
    except Exception:
        return default


_REGION_LABELS = {
    "INDO_PACIFIC": "Indo-Pacific",
    "US": "United States",
    "EU": "Europe",
    "MENA": "Middle East & N. Africa",
    "EURASIA": "Eurasia",
    "AMERICAS": "Americas",
    "AFRICA": "Africa",
    "GLOBAL": "Global",
}


def _human_region(code: str) -> str:
    return _REGION_LABELS.get(str(code or "").upper(), str(code or "Global").replace("_", " ").title())


def _home_pulse_summary(dossiers: List[Dict[str, Any]]) -> Dict[str, Any]:
    conn = db.get_db_connection()
    try:
        cv_cnt = int(conn.execute("SELECT COUNT(*) FROM dossiers WHERE status = 'active' AND cross_verified_at != ''").fetchone()[0])
        top_fact_row = conn.execute(
            """
            SELECT metric_name, metric_value, period, dataset_name
            FROM dossier_facts
            ORDER BY id DESC LIMIT 1
            """
        ).fetchone()
    finally:
        conn.close()

    arcs = hubs.get_story_arcs(min_chapters=2, limit=20)
    top_brief = dossiers[0] if dossiers else None
    macro_anchor = dict(top_fact_row) if top_fact_row else None
    return {
        "top_brief": top_brief,
        "cross_verified_count": cv_cnt,
        "macro_anchor": macro_anchor,
        "arc_count": len(arcs),
    }


def _global_stats() -> Dict[str, int]:
    def _build():
        conn = db.get_db_connection()
        try:
            d_cnt = int(conn.execute("SELECT COUNT(*) FROM dossiers WHERE status = 'active'").fetchone()[0])
            a_cnt = int(conn.execute("SELECT COUNT(*) FROM articles").fetchone()[0])
            f_cnt = int(conn.execute("SELECT COUNT(*) FROM dossier_facts").fetchone()[0])
            w_cnt = int(conn.execute("SELECT COUNT(*) FROM watched_urls WHERE active = 1").fetchone()[0])
            ai_d = int(conn.execute("SELECT COUNT(*) FROM dossiers WHERE status = 'active' AND synthesis_mode IN ('qwen3-4b', 'qwen2.5-3b')").fetchone()[0])
            ai_deep = int(conn.execute("SELECT COUNT(*) FROM dossier_deep_analysis WHERE analysis_mode = 'zerogpu-deep'").fetchone()[0])
            return {
                "dossiers": d_cnt,
                "articles": a_cnt,
                "facts": f_cnt,
                "watched_urls": w_cnt,
                "ai_synthesized": ai_d,
                "ai_deep_reports": ai_deep,
            }
        finally:
            conn.close()

    return _mem_cached("global_stats", 30.0, _build)


def _format_chart_row(row: Dict[str, Any]) -> Dict[str, Any]:
    series = _safe_json_loads(row.get("series_json"), [])
    spec = {
        "title": row.get("title", ""),
        "chart_type": row.get("chart_type", "line"),
        "unit": row.get("unit", ""),
        "event_date": row.get("event_date", ""),
        "series": series,
    }
    return {
        "id": int(row["id"]),
        "chart_key": str(row.get("chart_key", "")),
        "title": str(row.get("title", "")),
        "subtitle": str(row.get("subtitle", "")),
        "chart_type": str(row.get("chart_type", "line")),
        "unit": str(row.get("unit", "")),
        "event_date": str(row.get("event_date", "")),
        "dataset_name": str(row.get("dataset_name", "")),
        "safe_source_url": db.sanitize_http_url(row.get("source_url", "")),
        "series": series,
        "spec_json": json.dumps(spec),
    }


def _parse_iso_age_hours(raw_ts: str) -> float:
    from datetime import datetime, timezone

    s = str(raw_ts or "").strip()
    if not s:
        return 24.0
    if len(s) == 10 and s[4:5] == "-":
        s = f"{s}T00:00:00+00:00"
    elif s.endswith("Z"):
        s = f"{s[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds() / 3600.0
        return max(0.0, age)
    except Exception:
        return 24.0


_FOCUS_PRESETS = (
    ("", "Global"),
    ("IND", "India"),
    ("USA", "United States"),
    ("CHN", "China"),
    ("EUR", "Europe"),
    ("MENA", "Middle East"),
    ("RUS", "Russia"),
)


def _load_dossiers_list(
    pillar: str = "",
    q: str = "",
    region: str = "",
    focus: str = "",
    sort: str = "impact",
    limit: int = 24,
) -> List[Dict[str, Any]]:
    sort_mode = "latest" if str(sort or "").strip().lower() == "latest" else "impact"
    order_sql = (
        "d.updated_at DESC, d.id DESC"
        if sort_mode == "latest"
        else "d.impact_score DESC, (_cc > 0) DESC, d.event_date DESC, d.id DESC"
    )
    if q.strip():
        raw_rows = db.search_dossiers_fts(q.strip(), limit=limit * 2)
        if pillar in _cfg.PILLARS:
            raw_rows = [r for r in raw_rows if r.get("pillar") == pillar]
    else:
        conn = db.get_db_connection()
        try:
            fetch_lim = max(limit * 4, 80)
            if pillar in _cfg.PILLARS:
                rows = conn.execute(
                    f"""
                    SELECT d.*,
                           (SELECT COUNT(*) FROM dossier_facts f WHERE f.dossier_id = d.id) AS _fc,
                           (SELECT COUNT(*) FROM dossier_charts c WHERE c.dossier_id = d.id) AS _cc
                    FROM dossiers d
                    WHERE d.status = 'active' AND d.pillar = ?
                    ORDER BY {order_sql}
                    LIMIT ?
                    """,
                    (pillar, fetch_lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT d.*,
                           (SELECT COUNT(*) FROM dossier_facts f WHERE f.dossier_id = d.id) AS _fc,
                           (SELECT COUNT(*) FROM dossier_charts c WHERE c.dossier_id = d.id) AS _cc
                    FROM dossiers d
                    WHERE d.status = 'active'
                    ORDER BY {order_sql}
                    LIMIT ?
                    """,
                    (fetch_lim,),
                ).fetchall()
            raw_rows = [dict(r) for r in rows]
        finally:
            conn.close()

    if not raw_rows:
        return []

    reg_filter = region.strip().upper()
    focus_code = focus.strip().upper()

    conn = db.get_db_connection()
    try:
        out: List[Dict[str, Any]] = []
        for r in raw_rows:
            did = int(r["id"])
            c_list = [str(c).upper() for c in _safe_json_loads(r.get("countries_json"), [])]
            r_list = [str(x).upper() for x in _safe_json_loads(r.get("regions_json"), [])]
            pri_reg = str(r["region"]).upper()

            if reg_filter and pri_reg != reg_filter and reg_filter not in r_list:
                continue
            if focus_code:
                if focus_code in _cfg.COUNTRY_REGISTRY:
                    if focus_code not in c_list:
                        continue
                elif focus_code in _REGION_LABELS:
                    if pri_reg != focus_code and focus_code not in r_list:
                        continue

            fc = int(r["_fc"]) if "_fc" in r else int(conn.execute("SELECT COUNT(*) FROM dossier_facts WHERE dossier_id = ?", (did,)).fetchone()[0])
            cc = int(r["_cc"]) if "_cc" in r else int(conn.execute("SELECT COUNT(*) FROM dossier_charts WHERE dossier_id = ?", (did,)).fetchone()[0])
            imp = int(r.get("impact_score") or 0)
            ts_raw = str(r.get("updated_at") or r.get("created_at") or r.get("event_date") or "")
            age_h = _parse_iso_age_hours(ts_raw)
            age_lbl, is_new = tools.format_relative_age(ts_raw)
            effective_rank = imp - (age_h * 0.45) + (15.0 if cc > 0 else 0.0) + (8.0 if fc > 0 else 0.0)
            out.append({
                "id": did,
                "slug": str(r["slug"]),
                "title": str(r["title"]),
                "pillar": str(r["pillar"]),
                "pillar_label": str(_cfg.PILLARS.get(str(r["pillar"]), {}).get("short", str(r["pillar"]).title())),
                "region": str(r["region"]),
                "region_label": _human_region(str(r["region"])),
                "regions": r_list,
                "region_count": max(1, len(r_list)),
                "countries": c_list,
                "event_date": str(r["event_date"]),
                "age_label": age_lbl,
                "is_new": is_new,
                "bullets": _safe_json_loads(r.get("brief_bullets_json"), []),
                "source_count": int(r.get("source_count", 1)),
                "impact_score": imp,
                "impact_tier": "HIGH" if imp >= 60 else ("MEDIUM" if imp >= 35 else "LOW"),
                "verification_status": str(r.get("verification_status", "verified")),
                "synthesis_mode": str(r.get("synthesis_mode", "deterministic")),
                "fact_count": fc,
                "chart_count": cc,
                "top_fact": None,
                "sparkline": None,
                "_rank": effective_rank,
                "_ts": ts_raw,
            })
        if not q.strip():
            if sort_mode == "latest":
                out.sort(key=lambda x: (x["_ts"], x["id"]), reverse=True)
            else:
                out.sort(key=lambda x: (-x["_rank"], -x["id"]))
                high_med = [d for d in out if d["impact_score"] >= 30 or d["chart_count"] > 0 or d["fact_count"] > 0]
                if len(high_med) >= 4:
                    out = high_med
        sliced = out[:limit]
        for d in sliced:
            d.pop("_rank", None)
            d.pop("_ts", None)

        # Batch-attach 1 verified stat + 1 inline SVG sparkline per homepage card (2 fast SQL queries)
        if sliced:
            dids = [d["id"] for d in sliced]
            ph = ",".join("?" for _ in dids)
            fact_map: Dict[int, Dict[str, str]] = {}
            for fr in conn.execute(
                f"SELECT dossier_id, metric_name, metric_value, period FROM dossier_facts WHERE dossier_id IN ({ph}) ORDER BY id ASC",
                dids,
            ).fetchall():
                fdid = int(fr["dossier_id"])
                if fdid not in fact_map:
                    fact_map[fdid] = {
                        "name": str(fr["metric_name"]),
                        "value": str(fr["metric_value"]),
                        "period": str(fr["period"] or ""),
                    }
            spark_map: Dict[int, Dict[str, str]] = {}
            for cr in conn.execute(
                f"SELECT dossier_id, series_json FROM dossier_charts WHERE dossier_id IN ({ph}) ORDER BY id ASC",
                dids,
            ).fetchall():
                cdid = int(cr["dossier_id"])
                if cdid not in spark_map:
                    sp = tools.build_inline_sparkline_svg(str(cr["series_json"] or ""))
                    if sp:
                        spark_map[cdid] = sp
            for d in sliced:
                d["top_fact"] = fact_map.get(d["id"])
                d["sparkline"] = spark_map.get(d["id"])

        return sliced
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# HTML Routes
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def home_page(
    request: Request,
    pillar: str = Query(default=""),
    region: str = Query(default=""),
    focus: str = Query(default=""),
    sort: str = Query(default="impact"),
    q: str = Query(default=""),
):
    active_pillar = pillar.strip().lower() if pillar.strip().lower() in _cfg.PILLARS else ""
    active_region = region.strip().upper() if region.strip().upper() in _REGION_LABELS else ""
    valid_focus = {code for code, _lbl in _FOCUS_PRESETS}
    active_focus = focus.strip().upper() if focus.strip().upper() in valid_focus else ""
    active_sort = "latest" if sort.strip().lower() == "latest" else "impact"

    dossiers = _mem_cached(
        f"home_list:{active_pillar}:{active_region}:{active_focus}:{active_sort}:{q.strip().lower()[:40]}",
        45.0,
        lambda: _load_dossiers_list(
            pillar=active_pillar,
            region=active_region,
            focus=active_focus,
            sort=active_sort,
            q=q,
        ),
    )
    lead_chart = None
    if dossiers:
        conn = db.get_db_connection()
        try:
            ch_row = conn.execute(
                "SELECT * FROM dossier_charts WHERE dossier_id = ? ORDER BY id ASC LIMIT 1",
                (dossiers[0]["id"],),
            ).fetchone()
            if ch_row:
                lead_chart = _format_chart_row(dict(ch_row))
        finally:
            conn.close()

    from datetime import datetime, timezone

    edition_date = datetime.now(timezone.utc).strftime("%A, %B %d, %Y").upper()
    focus_label = dict(_FOCUS_PRESETS).get(active_focus, "Global")
    if active_focus or active_region or active_pillar or q.strip():
        live_wire = [
            {
                "slug": d["slug"],
                "title": d["title"],
                "pillar": d["pillar"],
                "pillar_label": d["pillar_label"],
                "impact_score": d["impact_score"],
                "age_label": d["age_label"],
                "is_new": d["is_new"],
            }
            for d in dossiers[:6]
        ]
    else:
        live_wire = _mem_cached("live_wire_6", 60.0, lambda: tools.build_live_wire_items(limit=6))
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "active_nav": "briefs",
            "active_pillar": active_pillar,
            "active_region": active_region,
            "active_focus": active_focus,
            "active_sort": active_sort,
            "edition_date": edition_date,
            "focus_label": focus_label,
            "focus_presets": _FOCUS_PRESETS,
            "q": q.strip(),
            "pillars": _cfg.PILLARS,
            "live_wire": live_wire,
            "world_pulse": _mem_cached("world_pulse", 90.0, tools.build_world_pulse_bar),
            "regions_summary": [],
            "top_countries": [],
            "dossiers": dossiers,
            "lead_chart": lead_chart,
            "stats": _global_stats(),
        },
    )


@app.get("/brief/{slug}", response_class=HTMLResponse)
def brief_detail_page(request: Request, slug: str, background_tasks: BackgroundTasks):
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossiers WHERE slug = ? LIMIT 1", (slug,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Intelligence brief not found.")
        d = dict(row)
        did = int(d["id"])
        fact_rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC", (did,)).fetchall()
        ]
        chart_rows = [
            _format_chart_row(dict(r))
            for r in conn.execute("SELECT * FROM dossier_charts WHERE dossier_id = ? ORDER BY id ASC", (did,)).fetchall()
        ]
        tier1_count = int(
            conn.execute("SELECT COUNT(*) FROM articles WHERE dossier_id = ? AND source_tier = 1", (did,)).fetchone()[0]
        )
        stripped_count = int(
            conn.execute("SELECT COUNT(*) FROM verification_audit WHERE dossier_id = ? AND passed = 0", (did,)).fetchone()[0]
        )
        art_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT id, title, summary, body_excerpt, source_name, source_tier, region, url, published_at FROM articles WHERE dossier_id = ? ORDER BY source_tier ASC, published_at DESC LIMIT 10",
                (did,),
            ).fetchall()
        ]
    finally:
        conn.close()

    story_numbers = visuals.extract_story_number_callouts(art_rows, max_items=4)
    for sn in story_numbers:
        sn["safe_url"] = db.sanitize_http_url(sn.get("url", ""))
    parent_arc = None

    for f in fact_rows:
        f["safe_source_url"] = db.sanitize_http_url(f.get("source_url", ""))

    # Load persisted deep analysis (<1ms) or construct zero-latency instant structured baseline
    persisted_deep = deep_analysis.load_deep_analysis(did)
    deep_is_persisted = persisted_deep is not None
    summary_blob = " ".join(str(a.get("summary") or "") for a in art_rows[:3])
    story_topics = visuals.detect_story_topics(str(d.get("title") or ""), summary_blob, pillar=str(d.get("pillar") or "trade"))

    if persisted_deep is not None:
        deep_ctx = persisted_deep
    else:
        prior_chapters = [
            c for c in ((parent_arc or {}).get("chapters") or [])
            if str(c.get("slug") or "") != slug
        ]
        instant = deep_analysis._synthesize_deep_deterministic(
            d, art_rows, fact_rows, story_topics, {}, prior_chapters
        )
        instant["narrative"]["safe_wiki_url"] = ""
        deep_ctx = {
            "bottom_line": instant["bottom_line"],
            "narrative": instant["narrative"],
            "actors": instant["actors"],
            "transmission": instant["transmission"],
            "winners_losers": instant["winners_losers"],
            "scenarios": instant["scenarios"],
            "regional_framing": deep_analysis.build_regional_framing(art_rows),
            "unknowns": deep_analysis.build_unknowns_list(d, art_rows, fact_rows),
            "sources_read_count": sum(1 for a in art_rows if len(str(a.get("body_excerpt") or "")) >= 120),
            "generated_at": "",
        }

    shock_sim = visuals.build_shock_simulator(d, fact_rows, story_topics)
    brief_updates = deep_analysis.get_dossier_updates(did, limit=5)

    quotes = _safe_json_loads(d.get("quotes_json"), [])
    for q_obj in quotes:
        if isinstance(q_obj, dict):
            q_obj["safe_url"] = db.sanitize_http_url(q_obj.get("url", ""))

    timeline = _safe_json_loads(d.get("timeline_json"), [])
    for ev in timeline:
        if isinstance(ev, dict):
            ev["safe_url"] = db.sanitize_http_url(ev.get("url", ""))

    divergent_claims = _safe_json_loads(d.get("divergent_claims_json"), [])
    for dc in divergent_claims:
        if isinstance(dc, dict):
            dc["safe_url"] = db.sanitize_http_url(dc.get("url", ""))

    impact = _safe_json_loads(d.get("impact_matrix_json"), {})
    impact_clean = {
        "immediate": impact.get("immediate") or [],
        "medium_term": impact.get("medium_term") or [],
        "structural": impact.get("structural") or [],
        "watch_triggers": [],
    }
    for trig in impact.get("watch_triggers") or []:
        if isinstance(trig, dict):
            t_copy = dict(trig)
            t_copy["safe_url"] = db.sanitize_http_url(t_copy.get("url", ""))
            impact_clean["watch_triggers"].append(t_copy)

    imp_bd = _safe_json_loads(d.get("impact_breakdown_json"), {})
    imp_score = int(d.get("impact_score") or 0)
    synth_mode = str(d.get("synthesis_mode", "deterministic"))
    ver_stat = str(d.get("verification_status", "verified"))
    dossier_ctx = {
        "id": did,
        "slug": str(d["slug"]),
        "title": str(d["title"]),
        "pillar": str(d["pillar"]),
        "pillar_label": str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title())),
        "region": str(d["region"]),
        "region_label": _human_region(str(d["region"])),
        "regions": _safe_json_loads(d.get("regions_json"), []),
        "countries": _safe_json_loads(d.get("countries_json"), []),
        "event_date": str(d["event_date"]),
        "impact_score": imp_score,
        "impact_tier": "HIGH" if imp_score >= 60 else ("MEDIUM" if imp_score >= 35 else "LOW"),
        "impact_breakdown": {
            "corroboration": int(imp_bd.get("corroboration", 0)),
            "official": int(imp_bd.get("official", 0)),
            "geo_weight": int(imp_bd.get("geo_weight", 0)),
            "shock": int(imp_bd.get("shock", 0)),
        },
        "source_count": int(d.get("source_count") or 1),
        "tier1_count": tier1_count,
        "stripped_count": stripped_count,
        "cross_verified_at": str(d.get("cross_verified_at") or ""),
        "verification_status": ver_stat,
        "verification_label": "Verified · 0 Hallucinations" if ver_stat == "verified" else "Verified (Ungrounded Claims Stripped)",
        "synthesis_mode": synth_mode,
        "synthesis_label": "AI Grounded Brief" if synth_mode in ("qwen3-4b", "qwen2.5-3b") else "Rule-Verified Brief",
        "brief_bullets": _safe_json_loads(d.get("brief_bullets_json"), []),
        "confirmed": _safe_json_loads(d.get("confirmed_json"), []),
        "unverified": _safe_json_loads(d.get("unverified_json"), []),
        "divergent_claims": divergent_claims,
        "quotes": quotes,
        "timeline": timeline,
        "impact_matrix": impact_clean,
    }

    public_base = _public_base_url(request)
    canonical_url = f"{public_base}/brief/{slug}"
    og_image_url = f"{public_base}/og/{slug}.png"

    # Silent on-visit auto-enrichment when a freshly arrived brief lacks facts or full deep analysis
    if os.getenv("MERIDIAN_TESTING", "").strip() != "1":
        needs_facts = len(fact_rows) == 0
        needs_deep = not deep_is_persisted
        if needs_facts or needs_deep:
            background_tasks.add_task(_bg_enrich_dossier, did, needs_facts, needs_deep)

    # Zero-dead-end interconnection: connected stories, next top story, and bilateral Compare promo
    connected_stories = tools.find_connected_dossiers(
        did, dossier_ctx["countries"], dossier_ctx["pillar"], limit=3
    )
    next_story = tools.find_next_top_story(slug)
    country_names_map = {k: str(v["name"]) for k, v in _cfg.COUNTRY_REGISTRY.items()}
    compare_promo = None
    valid_countries = [c for c in dossier_ctx["countries"] if c in country_names_map]
    if len(valid_countries) >= 2:
        ca, cb = valid_countries[0], valid_countries[1]
        compare_promo = {
            "iso_a": ca,
            "iso_b": cb,
            "name_a": country_names_map[ca],
            "name_b": country_names_map[cb],
            "url": tools.compare_seo_path(ca, cb),
        }
    social_post_text = tools.build_social_post_text(
        dossier_ctx, deep_ctx, story_numbers, canonical_url=canonical_url
    )

    # Reading time estimate + clean plain-English audio script for 1-click Web Speech reader
    nar = deep_ctx.get("narrative") or {}
    listen_parts = [
        dossier_ctx["title"],
        str(deep_ctx.get("bottom_line") or ""),
        " ".join(dossier_ctx["brief_bullets"]),
        str(nar.get("trigger") or ""),
        str(nar.get("mechanics") or ""),
        str(nar.get("historical_context") or ""),
    ]
    listen_text = ". ".join(p.strip().rstrip(".") for p in listen_parts if p and p.strip())
    word_count = len(listen_text.split())
    read_minutes = max(1, round(word_count / 210.0))

    # Compact Affected-Region Mini-Map spec (uses bundled India-POV Natural Earth GeoJSON)
    cp_lookup = {str(cp["key"]): cp for cp in tools.STRATEGIC_CHOKEPOINTS}
    story_chokepoints = []
    for cp_key in visuals.detect_chokepoints(dossier_ctx["title"], summary_blob):
        cp_meta = cp_lookup.get(cp_key)
        if cp_meta:
            story_chokepoints.append({
                "key": cp_key,
                "name": str(cp_meta["name"]),
                "lat": float(cp_meta["lat"]),
                "lon": float(cp_meta["lon"]),
            })
    story_map_spec = None
    if valid_countries or story_chokepoints:
        story_map_spec = {
            "countries": [{"iso3": c, "name": country_names_map[c]} for c in valid_countries],
            "chokepoints": story_chokepoints,
        }

    json_ld_obj = {
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": dossier_ctx["title"],
        "datePublished": dossier_ctx["event_date"],
        "description": (deep_ctx.get("bottom_line") or dossier_ctx["title"])[:260],
        "image": [og_image_url],
        "mainEntityOfPage": canonical_url,
        "publisher": {"@type": "Organization", "name": "Meridian Geopolitical Intelligence"},
        "articleSection": dossier_ctx["pillar_label"],
    }
    json_ld_str = json.dumps(json_ld_obj).replace("</", "<\\/")

    return templates.TemplateResponse(
        request,
        "dossier.html",
        {
            "active_nav": "briefs",
            "dossier": dossier_ctx,
            "deep": deep_ctx,
            "deep_is_persisted": deep_is_persisted,
            "shock_sim": shock_sim,
            "shock_sim_json": json.dumps(shock_sim) if shock_sim else "",
            "brief_updates": brief_updates,
            "json_ld_str": json_ld_str,
            "canonical_url": canonical_url,
            "og_image_url": og_image_url,
            "social_post_text": social_post_text,
            "read_minutes": read_minutes,
            "listen_text": listen_text[:4500],
            "story_map_spec": story_map_spec,
            "story_map_json": json.dumps(story_map_spec) if story_map_spec else "",
            "connected_stories": connected_stories,
            "next_story": next_story,
            "compare_promo": compare_promo,
            "facts": fact_rows,
            "key_kpis": fact_rows[:4],
            "story_numbers": story_numbers,
            "parent_arc": parent_arc,
            "country_names": country_names_map,
            "charts": chart_rows,
            "analyst_lenses": ai_analyst.ANALYST_LENSES,
            "stats": _global_stats(),
        },
    )


@app.get("/embed/chart/{chart_id}", response_class=HTMLResponse)
def embed_chart_page(request: Request, chart_id: int):
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossier_charts WHERE id = ? LIMIT 1", (chart_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Chart not found.")
    return templates.TemplateResponse(
        request,
        "embed_chart.html",
        {"chart": _format_chart_row(dict(row))},
    )


@app.get("/watcher", response_class=HTMLResponse)
def watcher_page(
    request: Request,
    prefill: str = Query(default=""),
    label: str = Query(default=""),
):
    watches = watcher.list_public_watched_urls()
    for w in watches:
        w["safe_url"] = db.sanitize_http_url(w.get("url", ""))
        diff_raw = str(w.get("latest_diff") or "")
        w["diff_lines"] = [ln for ln in diff_raw.splitlines() if ln.strip()][:25]

    return templates.TemplateResponse(
        request,
        "watcher.html",
        {
            "active_nav": "watcher",
            "watches": watches,
            "prefill_url": db.sanitize_http_url(prefill),
            "prefill_label": label[:100],
            "max_watches": _cfg.MAX_WATCHES_PER_USER,
            "message": "",
            "error": "",
            "stats": _global_stats(),
        },
    )


@app.post("/watcher/subscribe", response_class=HTMLResponse)
def watcher_subscribe_form(
    request: Request,
    url: str = Form(...),
    label: str = Form(default=""),
    channel: str = Form(default="web"),
    destination: str = Form(default=""),
):
    client_ip = request.client.host if request.client else "unknown"
    message = ""
    error = ""
    status_code = 200

    if not _check_rate_limit(client_ip):
        error = "Rate limit exceeded. Please wait before adding more watches."
        status_code = 429
    else:
        sub_raw = destination.strip() or f"ip:{client_ip}"
        try:
            res = watcher.register_watch(
                url=url,
                subscriber_raw=sub_raw,
                channel=channel,
                destination=destination,
                label=label,
            )
            dedup_note = " (joined existing deduplicated monitor)" if res["deduplicated"] else ""
            message = f"Now watching {res['label']}{dedup_note}."
        except ValueError as exc:
            error = str(exc)
            status_code = 400

    watches = watcher.list_public_watched_urls()
    for w in watches:
        w["safe_url"] = db.sanitize_http_url(w.get("url", ""))
        diff_raw = str(w.get("latest_diff") or "")
        w["diff_lines"] = [ln for ln in diff_raw.splitlines() if ln.strip()][:25]

    return templates.TemplateResponse(
        request,
        "watcher.html",
        {
            "active_nav": "watcher",
            "watches": watches,
            "prefill_url": "",
            "prefill_label": "",
            "max_watches": _cfg.MAX_WATCHES_PER_USER,
            "message": message,
            "error": error,
            "stats": _global_stats(),
        },
        status_code=status_code,
    )


@app.get("/countries", response_class=HTMLResponse)
def countries_index_page(request: Request, region: str = Query(default="")):
    active_region = region.strip().upper()
    all_regions = sorted({str(m.get("region", "GLOBAL")) for m in _cfg.COUNTRY_REGISTRY.values()})
    if active_region and active_region not in all_regions:
        active_region = ""
    countries = hubs.get_country_index(region_filter=active_region)
    return templates.TemplateResponse(
        request,
        "countries.html",
        {
            "active_nav": "countries",
            "active_region": active_region,
            "regions": all_regions,
            "countries": countries,
            "stats": _global_stats(),
        },
    )


@app.get("/country/{iso3}", response_class=HTMLResponse)
def country_detail_page(request: Request, iso3: str):
    hub = hubs.get_country_hub(iso3)
    if not hub:
        raise HTTPException(status_code=404, detail="Country not found in Meridian registry.")
    hub["region_label"] = _human_region(hub.get("region", ""))
    all_countries = sorted(
        [{"iso3": k, "name": str(v["name"])} for k, v in _cfg.COUNTRY_REGISTRY.items()],
        key=lambda x: x["name"],
    )
    compare_links = [
        {
            "iso3": str(p["iso3"]),
            "name": str(p["name"]),
            "url": tools.compare_seo_path(str(hub["iso3"]), str(p["iso3"])),
        }
        for p in (hub.get("top_partners") or [])[:4]
    ]
    if not compare_links:
        fallback_partner = "USA" if str(hub["iso3"]) != "USA" else "IND"
        compare_links.append(
            {
                "iso3": fallback_partner,
                "name": str(_cfg.COUNTRY_REGISTRY[fallback_partner]["name"]),
                "url": tools.compare_seo_path(str(hub["iso3"]), fallback_partner),
            }
        )
    return templates.TemplateResponse(
        request,
        "country.html",
        {
            "active_nav": "countries",
            "hub": hub,
            "compare_links": compare_links,
            "all_countries": all_countries,
            "stats": _global_stats(),
        },
    )


@app.get("/arcs", response_class=HTMLResponse)
def story_arcs_page(request: Request):
    arcs = hubs.get_story_arcs(min_chapters=2, limit=25)
    return templates.TemplateResponse(
        request,
        "arcs.html",
        {
            "active_nav": "arcs",
            "arcs": arcs,
            "stats": _global_stats(),
        },
    )


@app.get("/methodology", response_class=HTMLResponse)
def methodology_page(request: Request):
    return templates.TemplateResponse(
        request,
        "methodology.html",
        {"active_nav": "methodology", "stats": _global_stats()},
    )


@app.get("/about", response_class=HTMLResponse)
def about_page(request: Request):
    return templates.TemplateResponse(
        request,
        "about.html",
        {"active_nav": "about", "stats": _global_stats()},
    )


@app.get("/privacy", response_class=HTMLResponse)
def privacy_page(request: Request):
    return templates.TemplateResponse(
        request,
        "privacy.html",
        {"active_nav": "privacy", "stats": _global_stats()},
    )


@app.get("/contact", response_class=HTMLResponse)
def contact_page(request: Request):
    return templates.TemplateResponse(
        request,
        "contact.html",
        {"active_nav": "contact", "stats": _global_stats()},
    )


@app.get("/manifest.json")
def pwa_manifest():
    manifest_path = os.path.join(_cfg.BASE_DIR, "static", "manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as fp:
        return Response(
            content=fp.read(),
            media_type="application/manifest+json; charset=utf-8",
            headers={"Cache-Control": "public, max-age=86400"},
        )


# ---------------------------------------------------------------------------
# JSON & CSV API Routes
# ---------------------------------------------------------------------------
def _process_ram_mb() -> float:
    """Reads live process RSS memory in MB (Linux /proc/self/status or POSIX getrusage)."""
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as fp:
            for ln in fp:
                if ln.startswith("VmRSS:"):
                    return round(int(ln.split()[1]) / 1024.0, 1)
    except Exception:
        pass
    try:
        import resource, sys
        raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(raw / (1024.0 * 1024.0) if sys.platform == "darwin" else raw / 1024.0, 1)
    except Exception:
        return 0.0


@app.get("/health")
@app.get("/api/v1/health")
def health_endpoint():
    return {
        "status": "ok",
        "service": "meridian",
        "ram_mb": _process_ram_mb(),
        "feeds_configured": len(_cfg.RSS_FEEDS),
        "database": _global_stats(),
        "ai": ai_analyst.ai_status(),
        "worker": _WORKER.health_snapshot(),
    }


@app.get("/api/v1/dossiers")
def api_list_dossiers(pillar: str = Query(default=""), q: str = Query(default=""), limit: int = Query(default=15, ge=1, le=25)):
    return {"dossiers": _load_dossiers_list(pillar=pillar, q=q, limit=limit)}


@app.post("/api/v1/dossiers/{slug}/ask")
async def api_ask_dossier_ai(request: Request, slug: str):
    client_ip = _real_client_ip(request)
    if not _check_rate_limit(f"ai:{client_ip}", limit_per_hour=30):
        raise HTTPException(status_code=429, detail="AI Analyst rate limit exceeded. Please wait briefly.")

    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT id FROM dossiers WHERE slug = ? LIMIT 1", (slug,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Intelligence brief not found.")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    try:
        result = ai_analyst.ask_dossier_analyst(
            int(row["id"]),
            lens=str(body.get("lens") or ""),
            question=str(body.get("question") or ""),
        )
        return JSONResponse(result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/v1/dossiers/{slug}/deepen")
def api_deepen_dossier(request: Request, slug: str):
    """Triggers on-demand full-text Deep Intelligence Report generation and caches in SQLite."""
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(f"deepen:{client_ip}", limit_per_hour=20):
        raise HTTPException(status_code=429, detail="Deep analysis rate limit exceeded. Please wait briefly.")

    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT id FROM dossiers WHERE slug = ? LIMIT 1", (slug,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Intelligence brief not found.")

    did = int(row["id"])
    existing = deep_analysis.load_deep_analysis(did)
    if existing is not None:
        return JSONResponse({"status": "ok", "dossier_id": did, "already_deepened": True})

    res = deep_analysis.generate_deep_analysis(did, fetch_full_text=True, allow_llm=True)
    return JSONResponse(res)


@app.get("/api/v1/dossiers/{slug}/export.md")
def api_export_dossier_markdown(request: Request, slug: str):
    """Exports a clean, citation-ready Markdown intelligence brief for creators & analysts."""
    if os.getenv("MERIDIAN_TESTING", "").strip() != "1":
        cip = _real_client_ip(request)
        if not _check_rate_limit(f"export:{cip}", limit_per_hour=5, window_sec=3600.0):
            raise HTTPException(status_code=429, detail="Export limit reached (5 per hour). Please wait.")
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossiers WHERE slug = ? LIMIT 1", (slug,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Intelligence brief not found.")
        d = dict(row)
        did = int(d["id"])
        fact_rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC", (did,)).fetchall()
        ]
        art_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT title, summary, body_excerpt, source_name, source_tier, region, url, published_at FROM articles WHERE dossier_id = ? ORDER BY source_tier ASC, published_at DESC LIMIT 10",
                (did,),
            ).fetchall()
        ]
    finally:
        conn.close()

    for f in fact_rows:
        f["safe_source_url"] = db.sanitize_http_url(f.get("source_url", ""))
    story_numbers = visuals.extract_story_number_callouts(art_rows, max_items=4)
    for sn in story_numbers:
        sn["safe_url"] = db.sanitize_http_url(sn.get("url", ""))
    timeline = _safe_json_loads(d.get("timeline_json"), [])
    for ev in timeline:
        if isinstance(ev, dict):
            ev["safe_url"] = db.sanitize_http_url(ev.get("url", ""))

    imp_score = int(d.get("impact_score") or 0)
    dossier_ctx = {
        "title": str(d["title"]),
        "slug": str(d["slug"]),
        "pillar": str(d["pillar"]),
        "pillar_label": str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title())),
        "event_date": str(d["event_date"]),
        "impact_score": imp_score,
        "impact_tier": "High" if imp_score >= 60 else ("Medium" if imp_score >= 35 else "Low"),
        "source_count": int(d.get("source_count") or 1),
        "brief_bullets": _safe_json_loads(d.get("brief_bullets_json"), []),
        "timeline": timeline,
    }
    deep_obj = deep_analysis.load_deep_analysis(did)
    if deep_obj is None:
        summary_blob = " ".join(str(a.get("summary") or "") for a in art_rows[:3])
        topics = visuals.detect_story_topics(dossier_ctx["title"], summary_blob, pillar=dossier_ctx["pillar"])
        deep_obj = deep_analysis._synthesize_deep_deterministic(d, art_rows, fact_rows, topics, {}, [])

    base = str(request.base_url).rstrip("/")
    md = deep_analysis.build_markdown_export(
        dossier_ctx, deep_obj, fact_rows, story_numbers, canonical_url=f"{base}/brief/{slug}"
    )
    safe_slug = "".join(c for c in slug if c.isalnum() or c in ("-", "_"))[:60] or "brief"
    return Response(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="meridian_{safe_slug}.md"'},
    )


@app.get("/api/v1/countries")
def api_list_countries(region: str = Query(default="")):
    return {"countries": hubs.get_country_index(region_filter=region.strip().upper())}


@app.get("/api/v1/countries/{iso3}")
def api_country_hub(iso3: str):
    hub = hubs.get_country_hub(iso3)
    if not hub:
        raise HTTPException(status_code=404, detail="Country not found.")
    return hub


def _render_compare_response(request: Request, iso_a: str, iso_b: str) -> HTMLResponse:
    ca = str(iso_a or "IND").strip().upper()
    cb = str(iso_b or "USA").strip().upper()
    comp = _mem_cached(
        f"cmp:{ca}:{cb}",
        600.0,
        lambda: tools.build_country_comparison(
            ca, cb, fetch_live=(os.getenv("MERIDIAN_TESTING", "").strip() != "1")
        ),
    )
    all_countries = sorted(
        [(iso, str(m["name"]), tools.country_slug(iso)) for iso, m in _cfg.COUNTRY_REGISTRY.items()],
        key=lambda x: x[1],
    )
    canonical_path = tools.compare_seo_path(comp["iso_a"], comp["iso_b"])
    swap_path = tools.compare_seo_path(comp["iso_b"], comp["iso_a"])
    return templates.TemplateResponse(
        request,
        "compare.html",
        {
            "active_nav": "compare",
            "comp": comp,
            "canonical_url": f"{_public_base_url(request)}{canonical_path}",
            "swap_path": swap_path,
            "all_countries": all_countries,
            "stats": _global_stats(),
        },
    )


@app.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request, a: str = Query(default="IND"), b: str = Query(default="USA")):
    return _render_compare_response(request, a, b)


@app.get("/compare/{pair_slug}", response_class=HTMLResponse)
def compare_pair_slug_page(request: Request, pair_slug: str):
    pair = tools.resolve_compare_slug(pair_slug)
    if not pair:
        raise HTTPException(status_code=404, detail="Country comparison pair not found.")
    return _render_compare_response(request, pair[0], pair[1])


@app.get("/map", response_class=HTMLResponse)
def world_map_page(request: Request):
    return templates.TemplateResponse(
        request,
        "map.html",
        {
            "active_nav": "map",
            "map_data": _mem_cached("world_map", 180.0, tools.build_world_map_data),
            "stats": _global_stats(),
        },
    )


@app.get("/calendar", response_class=HTMLResponse)
def calendar_page(request: Request):
    return templates.TemplateResponse(
        request,
        "calendar.html",
        {
            "active_nav": "calendar",
            "events": tools.build_geopolitical_calendar(limit=30),
            "stats": _global_stats(),
        },
    )


@app.get("/api/v1/calendar")
def api_calendar():
    return {"events": tools.build_geopolitical_calendar(limit=30)}


@app.get("/desk", response_class=HTMLResponse)
def my_desk_page(request: Request):
    quick_isos = ("IND", "USA", "CHN", "EUR", "RUS", "IRN", "ISR", "SAU", "JPN", "TWN", "UKR", "GBR", "BRA", "AUS")
    quick_countries = [(iso, str(_cfg.COUNTRY_REGISTRY[iso]["name"])) for iso in quick_isos if iso in _cfg.COUNTRY_REGISTRY]
    return templates.TemplateResponse(
        request,
        "desk.html",
        {
            "active_nav": "desk",
            "quick_countries": quick_countries,
            "stats": _global_stats(),
        },
    )


@app.get("/daily", response_class=HTMLResponse)
def daily_digest_page(request: Request):
    return templates.TemplateResponse(
        request,
        "daily.html",
        {
            "active_nav": "daily",
            "digest": _mem_cached("daily_digest_5", 180.0, lambda: tools.build_daily_digest(limit=5)),
            "stats": _global_stats(),
        },
    )


@app.get("/daily.xml")
def daily_rss_feed(request: Request):
    base = str(request.base_url).rstrip("/")
    dig = tools.build_daily_digest(limit=5)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"><channel>',
        "<title>Meridian — 60-Second Daily World Brief</title>",
        f"<link>{_html.escape(base + '/daily')}</link>",
        "<description>Daily top-5 verified geopolitical developments backed by official datasets.</description>",
    ]
    for it in dig["items"]:
        link = f"{base}/brief/{it['slug']}"
        parts.append(
            "<item>"
            f"<title>{_html.escape(it['title'])}</title>"
            f"<link>{_html.escape(link)}</link>"
            f"<guid>{_html.escape(link)}</guid>"
            f"<description>{_html.escape(it['verdict'])}</description>"
            "</item>"
        )
    parts.append("</channel></rss>")
    return Response(content="\n".join(parts), media_type="application/rss+xml; charset=utf-8")


def _load_og_dossier_and_metric(slug: str):
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossiers WHERE slug = ? LIMIT 1", (slug,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Brief not found.")
        d = dict(row)
        top_fact = conn.execute(
            "SELECT metric_name, metric_value, period FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC LIMIT 1",
            (int(d["id"]),),
        ).fetchone()
    finally:
        conn.close()
    d["pillar_label"] = str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title()))
    metric_line = (
        f"{top_fact['metric_name']}: {top_fact['metric_value']} ({top_fact['period']})"
        if top_fact
        else ""
    )
    return d, metric_line


@app.get("/og/{slug}.png")
def og_share_card_png(slug: str):
    d, metric_line = _load_og_dossier_and_metric(slug)
    png_bytes = tools.build_og_png_card(d, top_metric=metric_line)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/og/{slug}.svg")
def og_share_card_svg(slug: str):
    d, metric_line = _load_og_dossier_and_metric(slug)
    svg = tools.build_og_svg_card(d, top_metric=metric_line)
    return Response(content=svg, media_type="image/svg+xml; charset=utf-8")


@app.get("/googlef2c100309c10b322.html")
def google_site_verification():
    return Response(
        content="google-site-verification: googlef2c100309c10b322.html",
        media_type="text/html; charset=utf-8",
    )


@app.get("/robots.txt")
def robots_txt(request: Request):
    base = _public_base_url(request)
    ai_blocks = "\n".join(
        f"User-agent: {bot}\nDisallow: /\n"
        for bot in (
            "GPTBot",
            "ChatGPT-User",
            "CCBot",
            "Bytespider",
            "ClaudeBot",
            "anthropic-ai",
            "PerplexityBot",
            "Amazonbot",
            "Meta-ExternalAgent",
            "Google-Extended",
            "AhrefsBot",
            "SemrushBot",
            "DataForSeoBot",
            "Scrapy",
        )
    )
    body = (
        f"{ai_blocks}\n"
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /embed/\n"
        "Disallow: /_internal/\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return Response(content=body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml")
@app.get("/sitemap-v2.xml")
def sitemap_xml(request: Request):
    base = _public_base_url(request)
    urls = [
        f"{base}/",
        f"{base}/daily",
        f"{base}/map",
        f"{base}/compare",
        f"{base}/countries",
        f"{base}/methodology",
        f"{base}/about",
    ]
    # Programmatic SEO pages: all country hubs + top 30 bilateral comparison pairs
    for iso in sorted(_cfg.COUNTRY_REGISTRY.keys()):
        urls.append(f"{base}/country/{iso}")
    for iso_a, iso_b in tools.TOP_SEO_COMPARE_PAIRS:
        urls.append(f"{base}{tools.compare_seo_path(iso_a, iso_b)}")

    conn = db.get_db_connection()
    try:
        rows = conn.execute(
            "SELECT slug, updated_at FROM dossiers WHERE status = 'active' ORDER BY impact_score DESC, event_date DESC LIMIT 200"
        ).fetchall()
    finally:
        conn.close()
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for u in urls:
        parts.append(f"<url><loc>{_html.escape(u)}</loc></url>")
    for r in rows:
        loc = f"{base}/brief/{r['slug']}"
        lastmod = str(r["updated_at"] or "")[:10]
        lm_tag = f"<lastmod>{_html.escape(lastmod)}</lastmod>" if lastmod else ""
        parts.append(f"<url><loc>{_html.escape(loc)}</loc>{lm_tag}</url>")
    parts.append("</urlset>")
    return Response(content="\n".join(parts), media_type="application/xml; charset=utf-8")


@app.get("/api/v1/map")
def api_world_map():
    return tools.build_world_map_data()


@app.get("/api/v1/daily")
def api_daily_digest():
    return tools.build_daily_digest(limit=5)


@app.get("/api/v1/arcs")
def api_story_arcs(min_chapters: int = Query(default=2, ge=1, le=10), limit: int = Query(default=20, ge=1, le=50)):
    return {"arcs": hubs.get_story_arcs(min_chapters=min_chapters, limit=limit)}


@app.get("/rss.xml")
def rss_feed(request: Request):
    base = _public_base_url(request)
    items = _load_dossiers_list(limit=10)
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0"><channel>',
        "<title>Meridian — Geopolitical Intelligence &amp; Data Briefs</title>",
        f"<link>{_html.escape(base)}</link>",
        "<description>Headline index of Meridian geopolitical intelligence briefs.</description>",
    ]
    for d in items:
        link = f"{base}/brief/{d['slug']}"
        teaser = (" ".join(d.get("bullets") or [])[:120].rstrip(" ,.;") + "... Read full brief & live charts on Meridian.")
        parts.append(
            "<item>"
            f"<title>{_html.escape(d['title'])}</title>"
            f"<link>{_html.escape(link)}</link>"
            f"<guid>{_html.escape(link)}</guid>"
            f"<category>{_html.escape(d['pillar'])}</category>"
            f"<description>{_html.escape(teaser)}</description>"
            "</item>"
        )
    parts.append("</channel></rss>")
    return Response(content="\n".join(parts), media_type="application/rss+xml; charset=utf-8")


@app.get("/feed.json")
def json_feed(request: Request):
    base = _public_base_url(request)
    items = _load_dossiers_list(limit=10)
    return JSONResponse(
        {
            "version": "https://jsonfeed.org/version/1.1",
            "title": "Meridian — Geopolitical Intelligence & Data Briefs",
            "home_page_url": base,
            "feed_url": f"{base}/feed.json",
            "items": [
                {
                    "id": f"{base}/brief/{d['slug']}",
                    "url": f"{base}/brief/{d['slug']}",
                    "title": d["title"],
                    "summary": (" ".join(d.get("bullets") or [])[:120].rstrip(" ,.;") + "..."),
                    "date_published": d["event_date"],
                    "tags": [d["pillar"], d["region"]] + list(d.get("countries") or []),
                }
                for d in items
            ],
        },
        media_type="application/feed+json",
    )


@app.get("/api/v1/charts/{chart_id}.json")
def api_chart_json(chart_id: int):
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossier_charts WHERE id = ? LIMIT 1", (chart_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Chart not found.")
    ch = _format_chart_row(dict(row))
    ch.pop("spec_json", None)
    return ch


@app.get("/api/v1/charts/{chart_id}.csv")
def api_chart_csv(chart_id: int):
    conn = db.get_db_connection()
    try:
        row = conn.execute("SELECT * FROM dossier_charts WHERE id = ? LIMIT 1", (chart_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Chart not found.")
    series = _safe_json_loads(row["series_json"], [])
    x_labels = sorted({str(pt["x"]) for s in series for pt in (s.get("points") or [])})

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["period"] + [str(s.get("name", "Series")) for s in series])
    series_maps = [{str(pt["x"]): pt.get("y", "") for pt in (s.get("points") or [])} for s in series]
    for x in x_labels:
        writer.writerow([x] + [m.get(x, "") for m in series_maps])

    safe_key = "".join(ch for ch in str(row["chart_key"]) if ch.isalnum() or ch in ("_", "-")) or "chart"
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="meridian_{safe_key}.csv"'},
    )


@app.get("/api/v1/watcher")
def api_list_watches():
    """Public list of monitored official URLs (strictly omits subscriber destinations)."""
    return {"watches": watcher.list_public_watched_urls()}


@app.post("/api/v1/watcher/subscribe")
async def api_watcher_subscribe(request: Request):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(status_code=429, detail="Rate limit exceeded.")

    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON body.")

    url = str(body.get("url") or "").strip()
    label = str(body.get("label") or "").strip()
    channel = str(body.get("channel") or "web").strip()
    destination = str(body.get("destination") or "").strip()
    sub_raw = destination or f"ip:{client_ip}"

    try:
        res = watcher.register_watch(
            url=url,
            subscriber_raw=sub_raw,
            channel=channel,
            destination=destination,
            label=label,
        )
        return JSONResponse(res, status_code=201)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------------------------------------------------------------------------
# Hugging Face Free Gradio / ZeroGPU Space Entrypoint (`python app.py` on 7860)
# Top-level `@spaces.GPU` ensures ZeroGPU detects the handler during startup,
# while `/` continues serving the full ExtrovertNerd Meridian HTML portal.
# ---------------------------------------------------------------------------
def _meridian_status_text() -> str:
    try:
        st = _global_stats()
    except Exception:
        st = {"dossiers": 0, "articles": 0, "facts": 0, "watched_urls": 0}
    wk = _WORKER.health_snapshot()
    return (
        f"Meridian Geopolitical Intelligence\n"
        f"Briefs: {st['dossiers']} | Articles: {st['articles']} | "
        f"Official Facts: {st['facts']} | Watched URLs: {st['watched_urls']}\n"
        f"Worker running: {wk['worker_running']} | Cycles: {wk['cycles_completed']} | "
        f"LLM: {wk['llm'].get('status')}"
    )


@spaces.GPU
def _meridian_gpu_status() -> str:
    return _meridian_status_text()


if os.getenv("MERIDIAN_TESTING", "").strip() != "1":
    try:
        import gradio as gr  # type: ignore[import-not-found]

        with gr.Blocks(title="Meridian Telemetry Console") as _gradio_console:
            gr.Markdown("## Meridian — Geopolitical Intelligence Engine")
            gr.Markdown("Main editorial portal is served at `/` and REST API at `/api/v1/*`.")
            _box = gr.Textbox(
                label="Engine Status",
                value="Meridian Online — click Refresh for live vault & worker telemetry.",
                lines=4,
            )
            gr.Button("Refresh").click(fn=_meridian_gpu_status, outputs=_box)

        _mount_kwargs: Dict[str, Any] = {"path": "/gradio"}
        if "ssr_mode" in inspect.signature(gr.mount_gradio_app).parameters:
            _mount_kwargs["ssr_mode"] = False
        app = gr.mount_gradio_app(app, _gradio_console, **_mount_kwargs)
    except ImportError:
        pass
    except Exception as _gr_err:
        print(f"[MERIDIAN BOOT] Gradio mount notice: {_gr_err}", flush=True)


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("GRADIO_SERVER_PORT") or os.getenv("PORT") or "7860")
    print(f"[MERIDIAN BOOT] Starting Uvicorn on 0.0.0.0:{port}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=port, reload=False)

