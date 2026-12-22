"""
Meridian — SSRF-Guarded Tier-1 Official & Multi-Region RSS Harvester
with Fuzzy Wire Deduplication and Deterministic Pillar/Country Tagging.
"""

import difflib
import hashlib
import json
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

import feedparser
import requests
from bs4 import BeautifulSoup

import config as _cfg
from db import get_db_connection, init_db, safe_http_request, sanitize_http_url, utc_now_iso

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source", "at_medium", "at_campaign",
}

_BOILERPLATE_PATTERNS = (
    re.compile(r"appeared first on [^.\n]+", re.IGNORECASE),
    re.compile(r"the post [^.\n]+ appeared first on [^.\n]+", re.IGNORECASE),
    re.compile(r"sign up for [^.\n]+ newsletter", re.IGNORECASE),
    re.compile(r"read the full article at [^.\n]+", re.IGNORECASE),
    re.compile(r"click here to read [^.\n]+", re.IGNORECASE),
)

# Routine low-signal items, corporate M&A, fishing quotas & local bank clerk admin fluff
_NOISE_TITLE_RE = re.compile(
    r"\b("
    r"travel\s+advice|foreign\s+travel\s+advice|weekly\s+calendar|media\s+advisory|"
    r"remarks\s+by\s+president|press\s+conference\s+following|statement\s+by\s+president|"
    r"approves\s+.*\bacquisition\b|approves\s+acquisition\s+of|subject\s+to\s+conditions|"
    r"commission\s+clears|joint\s+control\s+of|sole\s+control\s+of|creation\s+of\s+a\s+joint\s+venture|"
    r"euro\s+banknotes?|design\s+for\s+new\s+euro|decisions\s+taken\s+by\s+the\s+governing\s+council|"
    r"fednow|instant\s+payments\s+infrastructure|credit\s+unions?\s+to\s+use\s+intermediaries|"
    r"enforcement\s+action\s+with\s+former\s+employee|prohibition\s+order|former\s+employee\s+of|"
    r"termination\s+of\s+enforcement|written\s+agreement\s+with\s+.*bank|"
    r"approval\s+of\s+application\s+by|bank\s+holding\s+company|fishing\s+opportunities|total\s+allowable\s+catches|"
    r"variable\s+rate\s+repo|vrr\s+auction|underwriting\s+auction|family\s+land\s+scheme|treasury\s+bills\s+auction|"
    r"call\s+for\s+papers|minutes\s+of\s+the\s+meeting|appoints\s+new\s+director|"
    r"supervisory\s+board\s+chair|commemorative\s+coin|"
    r"yojana|scoot(?:y|ies)|first\s+instalment|chief\s+minister|ration\s+card|panchayat|municipal\s+corp|"
    r"mla\s+|mlas\s+|free\s+bus\s+scheme|pension\s+scheme|bollywood|ipl\s+20\d\d|cricket|"
    r"horoscope|celebrity|box\s+office|cricket\s+score|football\s+match|weather\s+forecast|obituary"
    r")\b",
    re.IGNORECASE,
)

_STOPWORDS = frozenset({
    "the", "a", "an", "and", "or", "for", "of", "to", "in", "on", "at", "by", "with",
    "from", "as", "is", "are", "was", "were", "be", "been", "has", "have", "had",
    "it", "its", "that", "this", "over", "after", "into", "amid", "says", "say",
    "will", "new", "more", "than", "about", "under", "between",
})


def is_noise_title(title: str) -> bool:
    return bool(_NOISE_TITLE_RE.search(str(title or "")))


def prune_noise_dossiers(db_path: str = "") -> int:
    """Archives any active dossier whose headline matches the updated domestic/admin noise filter."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    archived = 0
    try:
        rows = conn.execute("SELECT id, title FROM dossiers WHERE status = 'active'").fetchall()
        bad_ids = [int(r["id"]) for r in rows if is_noise_title(str(r["title"] or ""))]
        if bad_ids:
            placeholders = ",".join("?" for _ in bad_ids)
            conn.execute(f"UPDATE dossiers SET status = 'archived' WHERE id IN ({placeholders})", bad_ids)
            conn.commit()
            archived = len(bad_ids)
    finally:
        conn.close()
    return archived


def canonicalize_url(raw_url: str) -> str:
    """Normalizes URL and strips tracking parameters while enforcing http/https."""
    clean = sanitize_http_url(raw_url)
    if not clean:
        return ""
    parsed = urllib.parse.urlsplit(clean)
    qs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
    filtered_qs = [(k, v) for k, v in qs if k.lower() not in _TRACKING_PARAMS]
    path = parsed.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        path,
        urllib.parse.urlencode(filtered_qs, doseq=True),
        "",
    ))


def article_id_for_url(canonical_url: str) -> str:
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:24]


def normalize_title(title: str) -> str:
    """Strips wire publisher suffixes and punctuation for fuzzy wire deduplication."""
    s = " ".join(str(title or "").split()).strip()
    # Strip trailing " - Publisher" or " | Publisher"
    s = re.sub(r"\s+[-|—–]\s+[A-Za-z0-9 .&]{2,35}$", "", s)
    s = re.sub(r"[^a-z0-9\s]", " ", s.lower())
    return " ".join(s.split())


def clean_html_text(raw_html: str, max_chars: int = 4000) -> str:
    """Strips hostile HTML tags and ad boilerplate into clean plain text."""
    if not raw_html or not isinstance(raw_html, str):
        return ""
    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "iframe", "noscript", "form", "svg", "nav", "footer"]):
        tag.decompose()
    text = " ".join(soup.get_text(separator=" ").split()).strip()
    for pat in _BOILERPLATE_PATTERNS:
        text = pat.sub("", text)
    text = " ".join(text.split()).strip()
    if len(text) > max_chars:
        cut = text[:max_chars]
        text = re.sub(r"\s+\S*$", "", cut).strip() or cut
    return text


def parse_published_iso(entry: Any) -> str:
    """Extracts an ISO-8601 UTC timestamp from a feedparser entry."""
    for key in ("published", "updated", "created"):
        val = entry.get(key) if hasattr(entry, "get") else getattr(entry, key, None)
        if not val:
            continue
        s = str(val).strip()
        m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", s)
        if m:
            return f"{m.group(1)}+00:00"
        try:
            dt = parsedate_to_datetime(s)
            if dt:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(timezone.utc).isoformat()
        except Exception:
            pass
    for key in ("published_parsed", "updated_parsed"):
        tp = entry.get(key) if hasattr(entry, "get") else getattr(entry, key, None)
        if tp:
            try:
                dt = datetime(*tp[:6], tzinfo=timezone.utc)
                return dt.isoformat()
            except Exception:
                pass
    return utc_now_iso()


def classify_pillar(title: str, summary: str = "", default_pillar: str = "trade") -> str:
    """Deterministically classifies an article into one of the 4 V1 geopolitical pillars."""
    hay = f" {title or ''} {title or ''} {summary or ''} ".lower()
    best_pillar = default_pillar if default_pillar in _cfg.PILLARS else "trade"
    best_score = 0
    for pillar_key, meta in _cfg.PILLARS.items():
        score = 0
        for kw in meta["keywords"]:
            kw_s = str(kw).lower()
            if " " in kw_s:
                if kw_s in hay:
                    score += 2
            else:
                if re.search(rf"\b{re.escape(kw_s)}\b", hay):
                    score += 1
        if score > best_score:
            best_score = score
            best_pillar = pillar_key
    return best_pillar


def extract_countries(text: str, default_region: str = "GLOBAL") -> Tuple[List[str], str]:
    """Deterministically extracts ISO3 country/bloc codes and primary region from text."""
    hay = f" {text or ''} ".lower()
    found: List[str] = []
    region_counts: Dict[str, int] = {}

    for iso3, meta in _cfg.COUNTRY_REGISTRY.items():
        matched = False
        for alias in meta["aliases"]:
            al = str(alias).lower()
            if al.endswith(" "):
                if f" {al}" in hay:
                    matched = True
                    break
            elif "." in al or " " in al:
                if al in hay:
                    matched = True
                    break
            else:
                if re.search(rf"\b{re.escape(al)}\b", hay):
                    matched = True
                    break
        if matched:
            found.append(iso3)
            reg = str(meta.get("region", "GLOBAL"))
            region_counts[reg] = region_counts.get(reg, 0) + 1

    primary_region = default_region or "GLOBAL"
    if region_counts:
        primary_region = sorted(region_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    return sorted(found), primary_region


def _title_tokens(norm_title: str) -> set:
    return {t for t in norm_title.split() if len(t) >= 3 and t not in _STOPWORDS}


def is_fuzzy_duplicate(
    title_norm: str,
    existing_norms: Sequence[str],
    *,
    seq_threshold: float = 0.80,
    jaccard_threshold: float = 0.65,
) -> bool:
    """Detects syndicated/rewritten wire duplicates across different publishers."""
    if not title_norm:
        return False
    toks = _title_tokens(title_norm)
    for other in existing_norms:
        if not other:
            continue
        if title_norm == other:
            return True
        if toks:
            other_toks = _title_tokens(other)
            if other_toks:
                inter = len(toks & other_toks)
                union = len(toks | other_toks)
                if union > 0 and (inter / union) >= jaccard_threshold and inter >= 3:
                    return True
        if difflib.SequenceMatcher(None, title_norm, other).ratio() >= seq_threshold:
            return True
    return False


def parse_feed_content(
    raw_bytes: bytes,
    feed_meta: Dict[str, Any],
    max_items: int = 15,
) -> List[Dict[str, Any]]:
    """Parses RSS/Atom bytes into normalized, tagged article dicts."""
    parsed = feedparser.parse(raw_bytes)
    source_name = str(feed_meta.get("name") or parsed.feed.get("title") or "Wire").strip()
    source_tier = int(feed_meta.get("tier", 2))
    feed_region = str(feed_meta.get("region", "GLOBAL"))
    default_pillar = str(feed_meta.get("default_pillar", "trade"))

    items: List[Dict[str, Any]] = []
    for entry in (parsed.entries or [])[:max_items]:
        raw_link = str(entry.get("link") or "").strip()
        canon_url = canonicalize_url(raw_link)
        if not canon_url:
            continue

        title = clean_html_text(str(entry.get("title") or ""), max_chars=280)
        if len(title) < 10 or _NOISE_TITLE_RE.search(title):
            continue

        raw_summary = str(entry.get("summary") or entry.get("description") or "")
        body_parts = [raw_summary]
        if entry.get("content"):
            for c_item in entry.get("content") or []:
                if isinstance(c_item, dict) and c_item.get("value"):
                    body_parts.append(str(c_item["value"]))
        body_excerpt = clean_html_text(" ".join(body_parts), max_chars=4000)
        summary = clean_html_text(raw_summary, max_chars=500) or body_excerpt[:500]

        combined_text = f"{title}. {summary}"
        pillar = classify_pillar(title, summary, default_pillar=default_pillar)
        countries, region = extract_countries(combined_text, default_region=feed_region)
        title_norm = normalize_title(title)
        pub_iso = parse_published_iso(entry)
        content_hash = hashlib.sha256(f"{title_norm}|{summary[:240]}".encode("utf-8")).hexdigest()[:32]

        items.append({
            "id": article_id_for_url(canon_url),
            "title": title,
            "summary": summary,
            "body_excerpt": body_excerpt or summary,
            "url": canon_url,
            "source_name": source_name,
            "source_tier": source_tier,
            "region": region,
            "pillar": pillar,
            "countries": countries,
            "published_at": pub_iso,
            "title_norm": title_norm,
            "content_hash": content_hash,
        })
    return items


def fetch_feed(
    feed_meta: Dict[str, Any],
    *,
    timeout: int = 8,
    max_items: int = 15,
) -> Dict[str, Any]:
    """Fetches and parses a single RSS feed behind the DNS-pinned SSRF guard."""
    url = str(feed_meta.get("url") or "").strip()
    name = str(feed_meta.get("name") or url)
    try:
        resp = safe_http_request(
            requests.get,
            url,
            max_redirects=3,
            max_bytes=4 * 1024 * 1024,
            headers={"User-Agent": _cfg.USER_AGENT, "Accept": "application/rss+xml, application/xml, text/xml, */*"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return {"name": name, "status": "http_error", "code": resp.status_code, "items": []}
        items = parse_feed_content(resp.content, feed_meta, max_items=max_items)
        return {"name": name, "status": "ok", "code": 200, "items": items}
    except Exception as exc:
        return {"name": name, "status": "error", "error": str(exc)[:180], "items": []}


def ingest_articles(
    items: Sequence[Dict[str, Any]],
    *,
    db_path: str = "",
    dedupe_window_hours: int = 72,
) -> Dict[str, int]:
    """
    Inserts normalized articles into SQLite with exact-URL and fuzzy-title wire deduplication.
    Tier-1 official items are never dropped in favor of a Tier-2 fuzzy duplicate.
    """
    init_db(db_path)
    now_iso = utc_now_iso()
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(hours=dedupe_window_hours)).isoformat()

    conn = get_db_connection(db_path)
    inserted = 0
    skipped_url = 0
    skipped_fuzzy = 0
    try:
        existing_urls = {
            str(r[0]) for r in conn.execute("SELECT url FROM articles").fetchall()
        }
        recent_rows = conn.execute(
            "SELECT title_norm, source_tier FROM articles WHERE first_seen_at >= ? ORDER BY first_seen_at DESC LIMIT 600",
            (cutoff_iso,),
        ).fetchall()
        recent_norms_all = [str(r["title_norm"]) for r in recent_rows]
        recent_norms_tier1 = [str(r["title_norm"]) for r in recent_rows if int(r["source_tier"]) == 1]

        # Sort so Tier-1 official releases are ingested before Tier-2 wires
        ordered = sorted(items, key=lambda x: (int(x.get("source_tier", 2)), str(x.get("published_at", ""))))

        for item in ordered:
            url = str(item.get("url") or "").strip()
            if not url or url in existing_urls:
                skipped_url += 1
                continue

            title_norm = str(item.get("title_norm") or normalize_title(item.get("title", "")))
            tier = int(item.get("source_tier", 2))
            # Tier-1 official statements only dedupe against other Tier-1 titles; Tier-2 dedupes against all recent
            compare_pool = recent_norms_tier1 if tier == 1 else recent_norms_all
            if is_fuzzy_duplicate(title_norm, compare_pool):
                skipped_fuzzy += 1
                continue

            countries = item.get("countries") or []
            if isinstance(countries, str):
                countries_json = countries
            else:
                countries_json = json.dumps(sorted(set(str(c) for c in countries)))

            conn.execute(
                """
                INSERT OR IGNORE INTO articles (
                    id, title, summary, body_excerpt, url, source_name, source_tier,
                    region, pillar, countries_json, published_at, first_seen_at,
                    title_norm, content_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(item["id"]),
                    str(item["title"]),
                    str(item.get("summary", "")),
                    str(item.get("body_excerpt", "")),
                    url,
                    str(item.get("source_name", "Wire")),
                    tier,
                    str(item.get("region", "GLOBAL")),
                    str(item.get("pillar", "trade")),
                    countries_json,
                    str(item.get("published_at", now_iso)),
                    now_iso,
                    title_norm,
                    str(item.get("content_hash", "")),
                ),
            )
            existing_urls.add(url)
            recent_norms_all.append(title_norm)
            if tier == 1:
                recent_norms_tier1.append(title_norm)
            inserted += 1

        conn.commit()
    finally:
        conn.close()

    return {
        "inserted": inserted,
        "skipped_url": skipped_url,
        "skipped_fuzzy": skipped_fuzzy,
    }


def harvest_extrovertnerd_geo(
    *,
    base_url: str = "",
    timeout: int = 6,
    max_items: int = 25,
) -> List[Dict[str, Any]]:
    """
    Reads public read-only `/feed.json` from News_gen_new (zero edits to News_gen_new)
    and keeps ONLY stories matching tech-geopolitics triggers (chips, export controls,
    sovereign cloud, cyber-conflict, satellite/defense).
    """
    root = (base_url or _cfg.EXTROVERTNERD_BASE_URL).rstrip("/")
    if not root:
        return []
    url = f"{root}/feed.json"
    try:
        resp = safe_http_request(
            requests.get,
            url,
            max_redirects=3,
            max_bytes=2 * 1024 * 1024,
            headers={"User-Agent": _cfg.USER_AGENT, "Accept": "application/json"},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []

    raw_items = data.get("items") if isinstance(data, dict) else []
    if not isinstance(raw_items, list):
        return []

    out: List[Dict[str, Any]] = []
    for entry in raw_items[:max_items]:
        if not isinstance(entry, dict):
            continue
        title = clean_html_text(str(entry.get("title") or ""), max_chars=280)
        summary = clean_html_text(str(entry.get("summary") or entry.get("content_text") or ""), max_chars=500)
        hay = f" {title} {summary} ".lower()
        if not any(kw in hay for kw in _cfg.TECH_GEO_KEYWORDS):
            continue

        canon_url = canonicalize_url(str(entry.get("external_url") or entry.get("url") or ""))
        if not canon_url or len(title) < 10:
            continue

        pillar = classify_pillar(title, summary, default_pillar="trade")
        countries, region = extract_countries(f"{title}. {summary}", default_region="GLOBAL")
        title_norm = normalize_title(title)
        pub_iso = str(entry.get("date_published") or utc_now_iso())
        content_hash = hashlib.sha256(f"{title_norm}|{summary[:240]}".encode("utf-8")).hexdigest()[:32]

        out.append({
            "id": article_id_for_url(canon_url),
            "title": title,
            "summary": summary,
            "body_excerpt": summary,
            "url": canon_url,
            "source_name": "ExtrovertNerd Tech-Geo",
            "source_tier": 2,
            "region": region,
            "pillar": pillar,
            "countries": countries,
            "published_at": pub_iso,
            "title_norm": title_norm,
            "content_hash": content_hash,
        })
    return out


def harvest_all_feeds(
    feeds: Optional[Sequence[Dict[str, Any]]] = None,
    *,
    db_path: str = "",
    max_workers: int = 10,
    max_items_per_feed: int = 10,
    timeout: int = 7,
    include_extrovertnerd: bool = True,
) -> Dict[str, Any]:
    """Concurrently harvests configured RSS feeds (+ filtered ExtrovertNerd feed) and serializes inserts."""
    feed_list = list(feeds) if feeds is not None else list(_cfg.RSS_FEEDS)
    all_items: List[Dict[str, Any]] = []
    feed_reports: List[Dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(feed_list) or 1))) as pool:
        futures = {
            pool.submit(fetch_feed, fm, timeout=timeout, max_items=max_items_per_feed): fm
            for fm in feed_list
        }
        for fut in as_completed(futures):
            res = fut.result()
            feed_reports.append({
                "name": res["name"],
                "status": res["status"],
                "count": len(res.get("items") or []),
            })
            all_items.extend(res.get("items") or [])

    en_items: List[Dict[str, Any]] = []
    if include_extrovertnerd and feeds is None:
        en_items = harvest_extrovertnerd_geo(timeout=6)
        all_items.extend(en_items)

    stats = ingest_articles(all_items, db_path=db_path)
    stats["feeds_checked"] = len(feed_list)
    stats["feeds_ok"] = sum(1 for r in feed_reports if r["status"] == "ok")
    stats["extrovertnerd_geo_matched"] = len(en_items)
    stats["reports"] = feed_reports
    return stats
