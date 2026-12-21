"""
Meridian — SSRF-Safe Live URL & Story Update Watcher with Global Deduplication.

Privacy Guardrail #2:
- `watch_subscriptions.destination` is strictly private and NEVER returned by any
  public query, route, API response, or log statement.
- Global deduplication: 50 subscribers watching the same official URL share 1 row
  in `watched_urls` and trigger 1 scrape per interval.
"""

import difflib
import hashlib
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests
from bs4 import BeautifulSoup

import config as _cfg
from db import (
    get_db_connection,
    init_db,
    resolve_and_validate_external_url,
    safe_http_request,
    utc_now_iso,
)
from harvester import canonicalize_url


def _hash_subscriber(raw_key: str) -> str:
    return hashlib.sha256(str(raw_key or "").strip().lower().encode("utf-8")).hexdigest()[:32]


def _url_hash(canon_url: str) -> str:
    return hashlib.sha256(canon_url.encode("utf-8")).hexdigest()[:32]


def clean_watched_page_html(raw_html: str, max_chars: int = 25000) -> str:
    """Strips boilerplate/hostile tags and normalizes text into clean diffable lines."""
    soup = BeautifulSoup(str(raw_html or "")[:300000], "html.parser")
    for tag in soup(["script", "style", "svg", "nav", "header", "footer", "noscript", "aside", "form", "input"]):
        tag.decompose()
    lines: List[str] = []
    for raw_line in soup.get_text("\n").splitlines():
        clean_line = " ".join(raw_line.split()).strip()
        if len(clean_line) >= 3:
            lines.append(clean_line)
    return "\n".join(lines)[:max_chars]


def compute_clean_diff(old_text: str, new_text: str, max_lines: int = 40) -> str:
    """Computes a compact, human-readable unified line diff (+/- lines only)."""
    old_lines = str(old_text or "").splitlines()
    new_lines = str(new_text or "").splitlines()
    delta = [
        ln
        for ln in difflib.unified_diff(old_lines, new_lines, n=1, lineterm="")
        if not ln.startswith(("+++", "---", "@@"))
    ]
    return "\n".join(delta[:max_lines])


def register_watch(
    url: str,
    subscriber_raw: str,
    *,
    channel: str = "web",
    destination: str = "",
    label: str = "",
    dossier_id: Optional[int] = None,
    check_interval_min: int = 60,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Validates URL via SSRF guard, enforces per-user watch cap, and globally deduplicates
    the URL in `watched_urls`. Never returns `destination` in the response dict.
    """
    if channel not in ("web", "telegram", "email"):
        raise ValueError("Invalid alert channel; must be web, telegram, or email.")

    clean_url, host, _ips = resolve_and_validate_external_url(url, require_https=False)
    canon_url = canonicalize_url(clean_url)
    if not canon_url:
        raise ValueError("Invalid HTTP/HTTPS URL.")

    sub_key = _hash_subscriber(subscriber_raw or "anonymous")
    u_hash = _url_hash(canon_url)
    clean_label = " ".join(str(label or host).split()).strip()[:120]
    clean_dest = str(destination or "").strip()[:200] if channel in ("telegram", "email") else ""
    now_iso = utc_now_iso()

    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        # Enforce per-user active watch cap (excluding re-subscribing to an already watched URL)
        existing_watch = conn.execute(
            "SELECT id FROM watched_urls WHERE url_hash = ? LIMIT 1",
            (u_hash,),
        ).fetchone()

        already_subscribed = False
        if existing_watch:
            sub_row = conn.execute(
                """
                SELECT id FROM watch_subscriptions
                WHERE watched_url_id = ? AND subscriber_key = ? AND channel = ? AND active = 1
                LIMIT 1
                """,
                (int(existing_watch["id"]), sub_key, channel),
            ).fetchone()
            already_subscribed = sub_row is not None

        if not already_subscribed:
            active_cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM watch_subscriptions WHERE subscriber_key = ? AND active = 1",
                    (sub_key,),
                ).fetchone()[0]
            )
            if active_cnt >= _cfg.MAX_WATCHES_PER_USER:
                raise ValueError(
                    f"Free limit reached ({_cfg.MAX_WATCHES_PER_USER} active watches per user)."
                )

        if existing_watch:
            watch_id = int(existing_watch["id"])
            deduplicated = True
        else:
            cur = conn.execute(
                """
                INSERT INTO watched_urls (
                    url, url_hash, label, dossier_id, check_interval_min, active, created_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (canon_url, u_hash, clean_label, dossier_id, max(15, int(check_interval_min)), now_iso),
            )
            watch_id = int(cur.lastrowid)
            deduplicated = False

        conn.execute(
            """
            INSERT INTO watch_subscriptions (
                watched_url_id, subscriber_key, channel, destination, active, created_at
            ) VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(watched_url_id, subscriber_key, channel) DO UPDATE SET
                destination = excluded.destination,
                active = 1
            """,
            (watch_id, sub_key, channel, clean_dest, now_iso),
        )
        watcher_count = int(
            conn.execute(
                "SELECT COUNT(DISTINCT subscriber_key) FROM watch_subscriptions WHERE watched_url_id = ? AND active = 1",
                (watch_id,),
            ).fetchone()[0]
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "ok",
        "watched_url_id": watch_id,
        "url": canon_url,
        "label": clean_label,
        "deduplicated": deduplicated,
        "watcher_count": watcher_count,
    }


def _dispatch_telegram_alert(chat_id: str, label: str, url: str, diff_text: str) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token or not chat_id:
        return False
    msg = f"Meridian URL Update: {label}\n{url}\n\nDiff excerpt:\n{diff_text[:800]}"
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": msg, "disable_web_page_preview": True},
            timeout=6,
        )
        return resp.status_code == 200
    except Exception:
        return False


def check_watched_url(watched_url_id: int, *, db_path: str = "", timeout: int = 10) -> Dict[str, Any]:
    """
    Fetches a single globally-deduplicated watched URL behind the SSRF guard,
    computes SHA-256 + clean unified diff against the previous snapshot, and dispatches
    alerts without ever exposing or logging subscriber destinations.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        w_row = conn.execute(
            "SELECT id, url, label, last_snapshot_hash FROM watched_urls WHERE id = ? LIMIT 1",
            (watched_url_id,),
        ).fetchone()
    finally:
        conn.close()

    if not w_row:
        return {"status": "not_found", "watched_url_id": watched_url_id}

    url = str(w_row["url"])
    label = str(w_row["label"] or url)
    now_iso = utc_now_iso()

    try:
        resp = safe_http_request(
            requests.get,
            url,
            max_redirects=3,
            max_bytes=4 * 1024 * 1024,
            headers={"User-Agent": _cfg.USER_AGENT},
            timeout=timeout,
        )
        status_code = int(getattr(resp, "status_code", 0) or 0)
        if status_code != 200:
            conn = get_db_connection(db_path)
            try:
                conn.execute(
                    "UPDATE watched_urls SET last_checked_at = ?, last_status_code = ?, consecutive_errors = consecutive_errors + 1 WHERE id = ?",
                    (now_iso, status_code, watched_url_id),
                )
                conn.commit()
            finally:
                conn.close()
            return {"status": "http_error", "code": status_code, "changed": False}

        raw_html = resp.content.decode("utf-8", errors="replace") if hasattr(resp, "content") else str(getattr(resp, "text", ""))
        cleaned = clean_watched_page_html(raw_html)
    except Exception as exc:
        conn = get_db_connection(db_path)
        try:
            conn.execute(
                "UPDATE watched_urls SET last_checked_at = ?, consecutive_errors = consecutive_errors + 1 WHERE id = ?",
                (now_iso, watched_url_id),
            )
            conn.commit()
        finally:
            conn.close()
        return {"status": "error", "error": str(exc)[:180], "changed": False}

    snap_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
    changed = False
    diff_text = ""
    alerts_sent = 0

    conn = get_db_connection(db_path)
    try:
        prev = conn.execute(
            "SELECT snapshot_hash, cleaned_text FROM page_snapshots WHERE watched_url_id = ? ORDER BY id DESC LIMIT 1",
            (watched_url_id,),
        ).fetchone()

        if prev is None:
            # First baseline snapshot
            conn.execute(
                """
                INSERT INTO page_snapshots (watched_url_id, snapshot_hash, cleaned_text, diff_unified, changed, captured_at)
                VALUES (?, ?, ?, '', 0, ?)
                """,
                (watched_url_id, snap_hash, cleaned, now_iso),
            )
        elif str(prev["snapshot_hash"]) != snap_hash:
            changed = True
            diff_text = compute_clean_diff(str(prev["cleaned_text"]), cleaned)
            conn.execute(
                """
                INSERT INTO page_snapshots (watched_url_id, snapshot_hash, cleaned_text, diff_unified, changed, captured_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (watched_url_id, snap_hash, cleaned, diff_text, now_iso),
            )

        conn.execute(
            """
            UPDATE watched_urls
            SET last_checked_at = ?, last_status_code = 200, last_snapshot_hash = ?, consecutive_errors = 0
            WHERE id = ?
            """,
            (now_iso, snap_hash, watched_url_id),
        )

        tg_targets: List[str] = []
        if changed:
            rows = conn.execute(
                "SELECT destination FROM watch_subscriptions WHERE watched_url_id = ? AND channel = 'telegram' AND active = 1 AND destination != ''",
                (watched_url_id,),
            ).fetchall()
            tg_targets = [str(r["destination"]) for r in rows]

        conn.commit()
    finally:
        conn.close()

    for chat_id in tg_targets:
        if _dispatch_telegram_alert(chat_id, label, url, diff_text):
            alerts_sent += 1

    return {
        "status": "ok",
        "watched_url_id": watched_url_id,
        "changed": changed,
        "snapshot_hash": snap_hash,
        "diff_unified": diff_text,
        "alerts_sent": alerts_sent,
    }


def check_due_watched_urls(*, db_path: str = "", limit: int = 10) -> Dict[str, int]:
    """Checks active watched URLs whose check interval has elapsed."""
    init_db(db_path)
    now_dt = datetime.now(timezone.utc)
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, check_interval_min, last_checked_at
            FROM watched_urls
            WHERE active = 1
            ORDER BY last_checked_at ASC
            LIMIT ?
            """,
            (max(1, int(limit) * 2),),
        ).fetchall()
    finally:
        conn.close()

    checked = 0
    changed_count = 0
    for r in rows:
        if checked >= limit:
            break
        last_str = str(r["last_checked_at"] or "")
        due = True
        if last_str:
            try:
                last_dt = datetime.fromisoformat(last_str.replace("Z", "+00:00"))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                if now_dt < last_dt + timedelta(minutes=int(r["check_interval_min"] or 60)):
                    due = False
            except Exception:
                due = True
        if due:
            res = check_watched_url(int(r["id"]), db_path=db_path)
            checked += 1
            if res.get("changed"):
                changed_count += 1
    return {"checked": checked, "changed": changed_count}


DEFAULT_OFFICIAL_WATCHES = (
    ("https://www.wto.org/english/news_e/news_e.htm", "WTO Latest Official News & Trade Notices"),
    ("https://www.federalreserve.gov/newsevents/pressreleases.htm", "US Federal Reserve Press Releases"),
    ("https://www.ecb.europa.eu/press/pr/html/index.en.html", "European Central Bank Press Releases"),
    ("https://ofac.treasury.gov/recent-actions", "US Treasury OFAC Recent Sanctions Actions"),
)


def seed_default_watches(*, db_path: str = "") -> int:
    """Seeds default public official pages once when watched_urls is empty."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        existing = int(conn.execute("SELECT COUNT(*) FROM watched_urls").fetchone()[0])
    finally:
        conn.close()
    if existing > 0:
        return 0

    added = 0
    for url, label in DEFAULT_OFFICIAL_WATCHES:
        try:
            register_watch(
                url=url,
                subscriber_raw="meridian:system",
                channel="web",
                destination="",
                label=label,
                db_path=db_path,
            )
            added += 1
        except Exception:
            continue
    return added


def list_public_watched_urls(*, db_path: str = "", limit: int = 30) -> List[Dict[str, Any]]:
    """
    Returns public metadata + latest diff for monitored official URLs.
    Strictly omits `watch_subscriptions.destination` and `subscriber_key`.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT
                w.id,
                w.url,
                w.label,
                w.dossier_id,
                w.last_checked_at,
                w.last_status_code,
                w.created_at,
                (SELECT COUNT(DISTINCT s.subscriber_key)
                 FROM watch_subscriptions s
                 WHERE s.watched_url_id = w.id AND s.active = 1) AS watcher_count,
                (SELECT ps.diff_unified
                 FROM page_snapshots ps
                 WHERE ps.watched_url_id = w.id AND ps.changed = 1
                 ORDER BY ps.id DESC LIMIT 1) AS latest_diff,
                (SELECT ps.captured_at
                 FROM page_snapshots ps
                 WHERE ps.watched_url_id = w.id AND ps.changed = 1
                 ORDER BY ps.id DESC LIMIT 1) AS last_changed_at
            FROM watched_urls w
            WHERE w.active = 1
            ORDER BY COALESCE(last_changed_at, w.created_at) DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 100)),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
