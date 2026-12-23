"""
Meridian — SQLite WAL + FTS5 Database Layer & DNS-Pinned SSRF Guard.
"""

import contextlib
import ipaddress
import os
import re
import socket
import sqlite3
import threading
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import config as _cfg

# ---------------------------------------------------------------------------
# DNS Pinning (Thread-Local) to Prevent DNS Rebinding Between Validation & Fetch
# ---------------------------------------------------------------------------
_DNS_PIN_LOCAL = threading.local()
_ORIG_GETADDRINFO = socket.getaddrinfo
_DNS_HOOK_LOCK = threading.Lock()
_DNS_HOOK_INSTALLED = False

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


def _pinned_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    pins = getattr(_DNS_PIN_LOCAL, "pins", None)
    if pins and isinstance(host, str):
        key = host.strip().lower().rstrip(".")
        if key in pins and pins[key]:
            pinned_ips = pins[key]
            results = []
            for ip_str in pinned_ips:
                try:
                    results.extend(_ORIG_GETADDRINFO(ip_str, port, family, type, proto, flags))
                except socket.gaierror:
                    continue
            if results:
                return results
    return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)


def _ensure_dns_hook() -> None:
    global _DNS_HOOK_INSTALLED
    if not _DNS_HOOK_INSTALLED:
        with _DNS_HOOK_LOCK:
            if not _DNS_HOOK_INSTALLED:
                socket.getaddrinfo = _pinned_getaddrinfo  # type: ignore[assignment]
                _DNS_HOOK_INSTALLED = True


@contextlib.contextmanager
def _pinned_dns_context(host: str, ips: List[str]):
    _ensure_dns_hook()
    prev = getattr(_DNS_PIN_LOCAL, "pins", None)
    new_pins = dict(prev) if isinstance(prev, dict) else {}
    if host and ips:
        new_pins[host.strip().lower().rstrip(".")] = list(ips)
    _DNS_PIN_LOCAL.pins = new_pins
    try:
        yield
    finally:
        _DNS_PIN_LOCAL.pins = prev


def _is_disallowed_ip(ip_obj: ipaddress._BaseAddress, allow_private: bool = False) -> bool:
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        return _is_disallowed_ip(mapped, allow_private=allow_private)
    if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_reserved or ip_obj.is_unspecified:
        return True
    if not allow_private:
        if ip_obj.is_private or ip_obj.is_loopback or not ip_obj.is_global:
            return True
        if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
            return True
    return False


def resolve_and_validate_external_url(
    url: Any,
    *,
    require_https: Optional[bool] = None,
    allow_private: bool = False,
    fail_closed_dns: Optional[bool] = None,
) -> Tuple[str, str, List[str]]:
    """
    Validates an external URL against SSRF vectors:
    - Only http/https, no embedded userinfo
    - Blocks metadata endpoints, localhost, *.internal, *.local
    - Resolves DNS and rejects private, loopback, link-local, CGNAT, and IPv4-mapped IPv6 IPs
    """
    clean = str(url or "").strip()
    parsed = urllib.parse.urlparse(clean)
    is_prod = os.getenv("ENV", "dev").lower() == "production"
    must_https = is_prod if require_https is None else bool(require_https)
    strict_dns = is_prod if fail_closed_dns is None else bool(fail_closed_dns)

    if parsed.scheme not in ("https", "http") or parsed.username or parsed.password:
        raise ValueError("URL must use http/https without embedded credentials.")
    if must_https and parsed.scheme != "https":
        raise ValueError("Production URLs require https://.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("URL missing hostname.")
    if (
        host in (
            "169.254.169.254",
            "169.254.170.2",
            "metadata.google.internal",
            "metadata.azure.internal",
            "localhost",
            "localhost.localdomain",
        )
        or host.endswith((".internal", ".local", ".localhost", ".localdomain"))
    ):
        raise ValueError("Metadata and internal endpoints are not allowed.")

    resolved_ips: List[str] = []
    try:
        ip = ipaddress.ip_address(host)
        if _is_disallowed_ip(ip, allow_private=allow_private):
            raise ValueError("Private/internal IP addresses are not allowed.")
        resolved_ips = [str(ip)]
    except ValueError as ve:
        if "not allowed" in str(ve):
            raise
        try:
            infos = _ORIG_GETADDRINFO(host, None)
            seen = set()
            for info in infos:
                resolved_ip = info[4][0].split("%", 1)[0]
                ip_obj = ipaddress.ip_address(resolved_ip)
                if _is_disallowed_ip(ip_obj, allow_private=allow_private):
                    raise ValueError("Private/internal IP addresses are not allowed.")
                if resolved_ip not in seen:
                    seen.add(resolved_ip)
                    resolved_ips.append(resolved_ip)
        except ValueError as dns_ve:
            if "not allowed" in str(dns_ve):
                raise
        except socket.gaierror:
            if strict_dns:
                raise ValueError("External hostname could not be resolved.")
    return clean, host, resolved_ips


def validate_external_url(url: Any, allow_private: bool = False) -> str:
    clean, _host, _ips = resolve_and_validate_external_url(
        url, require_https=False, allow_private=allow_private
    )
    return clean


def sanitize_http_url(url: Any) -> str:
    """Returns a safe http/https URL string for template hrefs, else empty string."""
    s = str(url or "").strip()
    if not s:
        return ""
    parsed = urllib.parse.urlparse(s)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return s
    return ""


def safe_http_request(
    requester: Callable[..., Any],
    url: str,
    *,
    max_redirects: int = 3,
    max_bytes: int = 8 * 1024 * 1024,
    require_https: Optional[bool] = None,
    allow_private: bool = False,
    fail_closed_dns: Optional[bool] = None,
    strip_sensitive_on_cross_origin: bool = True,
    **kwargs: Any,
):
    """
    Executes an HTTP request with SSRF protection on every redirect hop,
    DNS IP pinning, cross-origin sensitive header stripping, and streaming byte cap.
    """
    current_url = str(url or "").strip()
    orig_netloc = urllib.parse.urlparse(current_url).netloc.lower()
    req_kwargs = dict(kwargs)
    req_kwargs["allow_redirects"] = False
    if max_bytes and "stream" not in req_kwargs:
        req_kwargs["stream"] = True

    resp = None
    for _hop in range(max_redirects + 1):
        clean_url, host, ips = resolve_and_validate_external_url(
            current_url,
            require_https=require_https,
            allow_private=allow_private,
            fail_closed_dns=fail_closed_dns,
        )
        hop_kwargs = dict(req_kwargs)
        if _hop > 0 and strip_sensitive_on_cross_origin:
            cur_netloc = urllib.parse.urlparse(clean_url).netloc.lower()
            if cur_netloc != orig_netloc and isinstance(hop_kwargs.get("headers"), dict):
                hop_kwargs["headers"] = {
                    k: v
                    for k, v in hop_kwargs["headers"].items()
                    if str(k).lower() not in ("authorization", "x-api-key", "cookie")
                }

        with _pinned_dns_context(host, ips):
            resp = requester(clean_url, **hop_kwargs)

        code = int(getattr(resp, "status_code", 0) or 0)
        loc = ""
        if 300 <= code < 400 and hasattr(resp, "headers") and resp.headers:
            loc = str(resp.headers.get("location") or resp.headers.get("Location") or "").strip()
        if loc and _hop < max_redirects:
            try:
                if hasattr(resp, "close"):
                    resp.close()
            except Exception:
                pass
            current_url = urllib.parse.urljoin(clean_url, loc)
            continue

        if max_bytes:
            existing_buf = getattr(resp, "_content", None)
            if isinstance(existing_buf, (bytes, bytearray)):
                if len(existing_buf) > max_bytes:
                    raise ValueError(f"Response exceeded {max_bytes} bytes limit.")
            elif callable(getattr(resp, "iter_content", None)):
                chunks = []
                total_len = 0
                try:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if not chunk:
                            continue
                        total_len += len(chunk)
                        if total_len > max_bytes:
                            raise ValueError(f"Response exceeded {max_bytes} bytes limit.")
                        chunks.append(chunk)
                    if chunks:
                        resp._content = b"".join(chunks)
                except ValueError:
                    try:
                        if hasattr(resp, "close"):
                            resp.close()
                    except Exception:
                        pass
                    raise
                except Exception:
                    pass
            elif (
                hasattr(resp, "content")
                and isinstance(resp.content, (bytes, bytearray))
                and len(resp.content) > max_bytes
            ):
                raise ValueError(f"Response exceeded {max_bytes} bytes limit.")
        return resp
    return resp


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# SQLite WAL + FTS5 Connection & Schema Initialization
# ---------------------------------------------------------------------------
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: Set[Tuple[str, int]] = set()


def reset_init_db_cache() -> None:
    with _INIT_LOCK:
        _INITIALIZED_DBS.clear()


def get_db_connection(db_path: str = "") -> sqlite3.Connection:
    target = _cfg.get_db_path(db_path)
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(target, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=15000;")
    try:
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA cache_size=-16000;")
    except sqlite3.OperationalError:
        pass
    return conn


def init_db(db_path: str = "", *, force: bool = False) -> str:
    """Initializes the Meridian SQLite schema (WAL + FTS5 + triggers) idempotently (memoized per file inode)."""
    target = _cfg.get_db_path(db_path)
    abs_target = os.path.abspath(target)
    if not force:
        try:
            st = os.stat(abs_target)
            if st.st_size > 0 and (abs_target, int(st.st_ino)) in _INITIALIZED_DBS:
                return target
        except OSError:
            pass
    conn = get_db_connection(target)
    try:
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
        except sqlite3.OperationalError:
            pass
        cur = conn.cursor()

        cur.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version      TEXT PRIMARY KEY,
            applied_at   TEXT NOT NULL,
            notes        TEXT DEFAULT ''
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossiers (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            slug                TEXT UNIQUE NOT NULL,
            title               TEXT NOT NULL,
            pillar              TEXT NOT NULL CHECK (pillar IN ('trade', 'energy', 'sanctions', 'defense')),
            region              TEXT NOT NULL DEFAULT 'GLOBAL',
            countries_json      TEXT NOT NULL DEFAULT '[]',
            event_date          TEXT NOT NULL,
            status              TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived', 'draft')),
            brief_bullets_json  TEXT NOT NULL DEFAULT '[]',
            confirmed_json      TEXT NOT NULL DEFAULT '[]',
            unverified_json     TEXT NOT NULL DEFAULT '[]',
            timeline_json       TEXT NOT NULL DEFAULT '[]',
            quotes_json         TEXT NOT NULL DEFAULT '[]',
            impact_matrix_json  TEXT NOT NULL DEFAULT '{}',
            synthesis_mode      TEXT NOT NULL DEFAULT 'deterministic',
            verification_status TEXT NOT NULL DEFAULT 'verified',
            source_count        INTEGER NOT NULL DEFAULT 1,
            impact_score        INTEGER NOT NULL DEFAULT 0,
            impact_breakdown_json TEXT NOT NULL DEFAULT '{}',
            regions_json        TEXT NOT NULL DEFAULT '[]',
            divergent_claims_json TEXT NOT NULL DEFAULT '[]',
            cross_verified_at   TEXT DEFAULT '',
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL
        );
        """)

        # Idempotent additive upgrade for existing SQLite databases
        d_cols = {str(r[1]) for r in cur.execute("PRAGMA table_info(dossiers)").fetchall()}
        for col_name, col_def in (
            ("impact_score", "INTEGER NOT NULL DEFAULT 0"),
            ("impact_breakdown_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("regions_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("divergent_claims_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("cross_verified_at", "TEXT DEFAULT ''"),
        ):
            if col_name not in d_cols:
                cur.execute(f"ALTER TABLE dossiers ADD COLUMN {col_name} {col_def};")

        cur.execute("""
        CREATE TABLE IF NOT EXISTS articles (
            id              TEXT PRIMARY KEY,
            title           TEXT NOT NULL,
            summary         TEXT DEFAULT '',
            body_excerpt    TEXT DEFAULT '',
            url             TEXT UNIQUE NOT NULL,
            source_name     TEXT NOT NULL,
            source_tier     INTEGER NOT NULL DEFAULT 2,
            region          TEXT DEFAULT 'GLOBAL',
            pillar          TEXT DEFAULT 'trade',
            countries_json  TEXT NOT NULL DEFAULT '[]',
            published_at    TEXT NOT NULL,
            first_seen_at   TEXT NOT NULL,
            title_norm      TEXT NOT NULL,
            content_hash    TEXT NOT NULL,
            dossier_id      INTEGER REFERENCES dossiers(id) ON DELETE SET NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossier_facts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
            metric_name     TEXT NOT NULL,
            metric_value    TEXT NOT NULL,
            raw_value       REAL,
            unit            TEXT DEFAULT '',
            period          TEXT NOT NULL,
            country_iso3    TEXT DEFAULT '',
            dataset_name    TEXT NOT NULL,
            source_url      TEXT NOT NULL,
            fetched_at      TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossier_charts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
            chart_key       TEXT NOT NULL,
            title           TEXT NOT NULL,
            subtitle        TEXT DEFAULT '',
            chart_type      TEXT NOT NULL CHECK (chart_type IN ('line', 'bar', 'stacked_bar', 'area')),
            unit            TEXT DEFAULT '',
            event_date      TEXT DEFAULT '',
            series_json     TEXT NOT NULL,
            dataset_name    TEXT NOT NULL,
            source_url      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            UNIQUE(dossier_id, chart_key)
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS api_cache (
            cache_key       TEXT PRIMARY KEY,
            provider        TEXT NOT NULL,
            payload_json    TEXT NOT NULL,
            source_url      TEXT NOT NULL,
            fetched_at      TEXT NOT NULL,
            expires_at      TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS verification_audit (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            dossier_id      INTEGER REFERENCES dossiers(id) ON DELETE CASCADE,
            check_type      TEXT NOT NULL,
            passed          INTEGER NOT NULL,
            raw_excerpt     TEXT DEFAULT '',
            reason          TEXT DEFAULT '',
            created_at      TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS watched_urls (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            url                 TEXT UNIQUE NOT NULL,
            url_hash            TEXT UNIQUE NOT NULL,
            label               TEXT DEFAULT '',
            dossier_id          INTEGER REFERENCES dossiers(id) ON DELETE SET NULL,
            check_interval_min  INTEGER NOT NULL DEFAULT 60,
            last_checked_at     TEXT DEFAULT '',
            last_status_code    INTEGER DEFAULT 0,
            last_snapshot_hash  TEXT DEFAULT '',
            consecutive_errors  INTEGER NOT NULL DEFAULT 0,
            active              INTEGER NOT NULL DEFAULT 1,
            created_at          TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS page_snapshots (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            watched_url_id  INTEGER NOT NULL REFERENCES watched_urls(id) ON DELETE CASCADE,
            snapshot_hash   TEXT NOT NULL,
            cleaned_text    TEXT NOT NULL,
            diff_unified    TEXT DEFAULT '',
            changed         INTEGER NOT NULL DEFAULT 0,
            captured_at     TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS watch_subscriptions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            watched_url_id  INTEGER NOT NULL REFERENCES watched_urls(id) ON DELETE CASCADE,
            subscriber_key  TEXT NOT NULL,
            channel         TEXT NOT NULL CHECK (channel IN ('web', 'telegram', 'email')),
            destination     TEXT DEFAULT '',
            active          INTEGER NOT NULL DEFAULT 1,
            created_at      TEXT NOT NULL,
            UNIQUE(watched_url_id, subscriber_key, channel)
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossier_ai_cache (
            dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
            cache_key       TEXT NOT NULL,
            answer_text     TEXT NOT NULL,
            model_name      TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            PRIMARY KEY (dossier_id, cache_key)
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS ai_daily_usage (
            usage_date      TEXT PRIMARY KEY,
            call_count      INTEGER NOT NULL DEFAULT 0
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossier_deep_analysis (
            dossier_id            INTEGER PRIMARY KEY REFERENCES dossiers(id) ON DELETE CASCADE,
            bottom_line           TEXT NOT NULL DEFAULT '',
            narrative_json        TEXT NOT NULL DEFAULT '{}',
            actors_json           TEXT NOT NULL DEFAULT '[]',
            transmission_json     TEXT NOT NULL DEFAULT '[]',
            winners_losers_json   TEXT NOT NULL DEFAULT '{}',
            scenarios_json        TEXT NOT NULL DEFAULT '[]',
            regional_framing_json TEXT NOT NULL DEFAULT '[]',
            unknowns_json         TEXT NOT NULL DEFAULT '[]',
            sources_read_count    INTEGER NOT NULL DEFAULT 0,
            analysis_mode         TEXT NOT NULL DEFAULT 'deterministic',
            generated_at          TEXT NOT NULL
        );
        """)

        cur.execute("""
        CREATE TABLE IF NOT EXISTS dossier_updates (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            dossier_id      INTEGER NOT NULL REFERENCES dossiers(id) ON DELETE CASCADE,
            event_type      TEXT NOT NULL,
            summary         TEXT NOT NULL,
            created_at      TEXT NOT NULL
        );
        """)

        # Indexes
        cur.execute("CREATE INDEX IF NOT EXISTS idx_articles_dossier ON articles(dossier_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_articles_pillar_pub ON articles(pillar, published_at DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_articles_title_norm ON articles(title_norm);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_dossiers_pillar_date ON dossiers(pillar, event_date DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_dossiers_status ON dossiers(status, updated_at DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_facts_dossier ON dossier_facts(dossier_id);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_snapshots_watch ON page_snapshots(watched_url_id, id DESC);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_subs_watch ON watch_subscriptions(watched_url_id, active);")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_dossier_updates_did ON dossier_updates(dossier_id, id DESC);")

        # FTS5 Virtual Tables
        cur.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS dossiers_fts USING fts5(
            title, brief_bullets_json, countries_json, pillar,
            content='dossiers', content_rowid='id'
        );
        """)
        cur.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
            title, summary, source_name,
            content='articles', content_rowid='rowid'
        );
        """)

        # FTS5 Sync Triggers for dossiers
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS dossiers_ai AFTER INSERT ON dossiers BEGIN
            INSERT INTO dossiers_fts(rowid, title, brief_bullets_json, countries_json, pillar)
            VALUES (new.id, COALESCE(new.title, ''), COALESCE(new.brief_bullets_json, ''), COALESCE(new.countries_json, ''), COALESCE(new.pillar, ''));
        END;
        """)
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS dossiers_ad AFTER DELETE ON dossiers BEGIN
            INSERT INTO dossiers_fts(dossiers_fts, rowid, title, brief_bullets_json, countries_json, pillar)
            VALUES ('delete', old.id, COALESCE(old.title, ''), COALESCE(old.brief_bullets_json, ''), COALESCE(old.countries_json, ''), COALESCE(old.pillar, ''));
        END;
        """)
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS dossiers_au AFTER UPDATE ON dossiers BEGIN
            INSERT INTO dossiers_fts(dossiers_fts, rowid, title, brief_bullets_json, countries_json, pillar)
            VALUES ('delete', old.id, COALESCE(old.title, ''), COALESCE(old.brief_bullets_json, ''), COALESCE(old.countries_json, ''), COALESCE(old.pillar, ''));
            INSERT INTO dossiers_fts(rowid, title, brief_bullets_json, countries_json, pillar)
            VALUES (new.id, COALESCE(new.title, ''), COALESCE(new.brief_bullets_json, ''), COALESCE(new.countries_json, ''), COALESCE(new.pillar, ''));
        END;
        """)

        # FTS5 Sync Triggers for articles
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
            INSERT INTO articles_fts(rowid, title, summary, source_name)
            VALUES (new.rowid, COALESCE(new.title, ''), COALESCE(new.summary, ''), COALESCE(new.source_name, ''));
        END;
        """)
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
            INSERT INTO articles_fts(articles_fts, rowid, title, summary, source_name)
            VALUES ('delete', old.rowid, COALESCE(old.title, ''), COALESCE(old.summary, ''), COALESCE(old.source_name, ''));
        END;
        """)
        cur.execute("""
        CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE ON articles BEGIN
            INSERT INTO articles_fts(articles_fts, rowid, title, summary, source_name)
            VALUES ('delete', old.rowid, COALESCE(old.title, ''), COALESCE(old.summary, ''), COALESCE(old.source_name, ''));
            INSERT INTO articles_fts(rowid, title, summary, source_name)
            VALUES (new.rowid, COALESCE(new.title, ''), COALESCE(new.summary, ''), COALESCE(new.source_name, ''));
        END;
        """)

        conn.commit()
    finally:
        conn.close()
    try:
        st = os.stat(abs_target)
        with _INIT_LOCK:
            _INITIALIZED_DBS.add((abs_target, int(st.st_ino)))
    except OSError:
        pass
    return target


def _safe_fts_query(raw_query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9]{2,}", str(raw_query or ""))
    if not tokens:
        return ""
    return " ".join(f'"{t}"*' for t in tokens[:8])


def search_dossiers_fts(query: str, limit: int = 20, db_path: str = "") -> List[Dict[str, Any]]:
    fts_q = _safe_fts_query(query)
    if not fts_q:
        return []
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT d.*
            FROM dossiers_fts f
            JOIN dossiers d ON d.id = f.rowid
            WHERE dossiers_fts MATCH ?
            ORDER BY bm25(dossiers_fts), d.updated_at DESC
            LIMIT ?
            """,
            (fts_q, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def search_articles_fts(query: str, limit: int = 20, db_path: str = "") -> List[Dict[str, Any]]:
    fts_q = _safe_fts_query(query)
    if not fts_q:
        return []
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT a.*
            FROM articles_fts f
            JOIN articles a ON a.rowid = f.rowid
            WHERE articles_fts MATCH ?
            ORDER BY bm25(articles_fts), a.published_at DESC
            LIMIT ?
            """,
            (fts_q, max(1, min(int(limit), 100))),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
