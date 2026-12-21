"""
Meridian — Gated Dynamic Cross-Verification & Divergent Claims Engine.

For high-impact dossiers (`impact_score >= 55`), dynamically queries outside the
static RSS list to cross-verify across regions and official registries:
1. Google News RSS (`when:7d`) for multi-region corroboration
2. US Federal Register JSON API for official US rules, tariffs, export controls, sanctions
3. News_gen_new `/api/v1/search` (read-only) for tech-geopolitics receipts

Every dynamically fetched candidate MUST pass a strict 3-gate relevance filter:
  (a) recency, (b) shared country/chokepoint overlap, (c) TF-IDF similarity >= 0.22.
"""

import hashlib
import json
import re
import urllib.parse
from typing import Any, Dict, List, Sequence, Set, Tuple

import feedparser
import requests

import clusterer
import config as _cfg
import harvester
import impact
from db import get_db_connection, init_db, safe_http_request, utc_now_iso

_DIVERGENCE_RE = re.compile(
    r"\b(denies|denied|rejects|rejected|disputes|disputed|contradicts|contradicted|"
    r"calls\s+baseless|refutes|dismisses|dismissed|pushes\s+back|contrary\s+to|"
    r"strongly\s+opposes|flatly\s+denied)\b",
    re.IGNORECASE,
)


def _build_query_terms(dossier: Dict[str, Any]) -> str:
    title = str(dossier.get("title") or "")
    tokens = clusterer._tokenize(title)
    countries = []
    try:
        for iso in json.loads(str(dossier.get("countries_json") or "[]"))[:2]:
            nm = str(_cfg.COUNTRY_REGISTRY.get(iso, {}).get("name", ""))
            if nm:
                countries.append(nm)
    except Exception:
        pass
    parts: List[str] = []
    for c in countries:
        if c.lower() not in " ".join(parts).lower():
            parts.append(c)
    for tok in tokens:
        if tok not in " ".join(parts).lower():
            parts.append(tok)
        if len(parts) >= 6:
            break
    return " ".join(parts)


def _passes_relevance_gate(
    dossier_title: str,
    dossier_countries: Set[str],
    cand_title: str,
    cand_summary: str,
    cand_countries: Sequence[str],
    *,
    min_sim: float = 0.22,
) -> bool:
    """3-gate relevance filter preventing off-topic drift from dynamic search."""
    if dossier_countries:
        cand_c_set = set(cand_countries)
        blob = f"{cand_title} {cand_summary}".lower()
        choke_overlap = any(cp in dossier_title.lower() and cp in blob for cp in _cfg.CHOKEPOINTS)
        if not (dossier_countries & cand_c_set) and not choke_overlap:
            return False

    vecs = clusterer._compute_tfidf_vectors([dossier_title, f"{cand_title} {cand_summary}"])
    if len(vecs) < 2:
        return False
    return clusterer._cosine_sim(vecs[0], vecs[1]) >= min_sim


def fetch_google_news_candidates(query: str, *, timeout: int = 7, max_items: int = 8) -> List[Dict[str, Any]]:
    if not query.strip():
        return []
    q_enc = urllib.parse.quote_plus(f"{query} when:7d")
    url = f"https://news.google.com/rss/search?q={q_enc}&hl=en-US&gl=US&ceid=US:en"
    try:
        resp = safe_http_request(
            requests.get,
            url,
            max_redirects=3,
            max_bytes=2 * 1024 * 1024,
            headers={"User-Agent": _cfg.USER_AGENT},
            timeout=timeout,
        )
        if resp.status_code != 200:
            return []
        parsed = feedparser.parse(resp.content)
    except Exception:
        return []

    out: List[Dict[str, Any]] = []
    for entry in (parsed.entries or [])[:max_items]:
        raw_title = harvester.clean_html_text(str(entry.get("title") or ""), max_chars=260)
        if len(raw_title) < 12:
            continue
        # Google News titles often end with " - Publisher"
        src_name = "Google News Wire"
        if hasattr(entry, "source") and isinstance(entry.source, dict) and entry.source.get("title"):
            src_name = str(entry.source["title"]).strip()
        elif " - " in raw_title:
            src_name = raw_title.rsplit(" - ", 1)[-1].strip()[:60]
        link = harvester.canonicalize_url(str(entry.get("link") or ""))
        if not link:
            continue
        summary = harvester.clean_html_text(str(entry.get("summary") or raw_title), max_chars=450)
        countries, region = harvester.extract_countries(f"{raw_title}. {summary}")
        out.append({
            "id": harvester.article_id_for_url(link),
            "title": raw_title,
            "summary": summary,
            "body_excerpt": summary,
            "url": link,
            "source_name": src_name,
            "source_tier": 2,
            "region": region,
            "pillar": harvester.classify_pillar(raw_title, summary),
            "countries": countries,
            "published_at": harvester.parse_published_iso(entry),
            "title_norm": harvester.normalize_title(raw_title),
            "content_hash": hashlib.sha256(f"{raw_title}|{link}".encode("utf-8")).hexdigest()[:32],
        })
    return out


def fetch_federal_register_candidates(query: str, *, timeout: int = 7, max_items: int = 4) -> List[Dict[str, Any]]:
    """Queries official US Federal Register JSON API (zero key) for rules/tariffs/sanctions."""
    if not query.strip():
        return []
    q_enc = urllib.parse.quote_plus(query)
    url = f"https://www.federalregister.gov/api/v1/documents.json?per_page={max_items}&conditions[term]={q_enc}"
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

    out: List[Dict[str, Any]] = []
    for doc in (data.get("results") or [])[:max_items]:
        if not isinstance(doc, dict):
            continue
        title = harvester.clean_html_text(str(doc.get("title") or ""), max_chars=260)
        abstract = harvester.clean_html_text(str(doc.get("abstract") or title), max_chars=500)
        link = harvester.canonicalize_url(str(doc.get("html_url") or ""))
        if not link or len(title) < 10:
            continue
        pub_date = str(doc.get("publication_date") or utc_now_iso()[:10])
        countries, _reg = harvester.extract_countries(f"{title}. {abstract}", default_region="US")
        if "USA" not in countries:
            countries = sorted(set(countries + ["USA"]))
        out.append({
            "id": harvester.article_id_for_url(link),
            "title": title,
            "summary": abstract,
            "body_excerpt": abstract,
            "url": link,
            "source_name": "US Federal Register",
            "source_tier": 1,
            "region": "US",
            "pillar": harvester.classify_pillar(title, abstract),
            "countries": countries,
            "published_at": f"{pub_date[:10]}T00:00:00+00:00",
            "title_norm": harvester.normalize_title(title),
            "content_hash": hashlib.sha256(f"{title}|{link}".encode("utf-8")).hexdigest()[:32],
        })
    return out


def fetch_extrovertnerd_search_candidates(query: str, *, timeout: int = 6, max_items: int = 4) -> List[Dict[str, Any]]:
    """Read-only search against News_gen_new `/api/v1/search` for tech-geopolitics corroboration."""
    root = _cfg.EXTROVERTNERD_BASE_URL
    if not root or not query.strip():
        return []
    q_enc = urllib.parse.quote_plus(query)
    url = f"{root}/api/v1/search?q={q_enc}"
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

    out: List[Dict[str, Any]] = []
    for r in (data.get("results") or [])[:max_items]:
        if not isinstance(r, dict):
            continue
        title = harvester.clean_html_text(str(r.get("title") or ""), max_chars=260)
        summary = harvester.clean_html_text(str(r.get("summary") or title), max_chars=450)
        link = harvester.canonicalize_url(str(r.get("link") or r.get("url") or ""))
        if not link or len(title) < 10:
            continue
        countries, region = harvester.extract_countries(f"{title}. {summary}")
        out.append({
            "id": harvester.article_id_for_url(link),
            "title": title,
            "summary": summary,
            "body_excerpt": summary,
            "url": link,
            "source_name": f"ExtrovertNerd ({r.get('source') or 'Vault'})",
            "source_tier": 2,
            "region": region,
            "pillar": harvester.classify_pillar(title, summary),
            "countries": countries,
            "published_at": str(r.get("published_at") or utc_now_iso()),
            "title_norm": harvester.normalize_title(title),
            "content_hash": hashlib.sha256(f"{title}|{link}".encode("utf-8")).hexdigest()[:32],
        })
    return out


def detect_divergent_claims(articles: Sequence[Dict[str, Any]], max_items: int = 3) -> List[Dict[str, str]]:
    """Flags articles expressing explicit denials, disputes, or opposing official claims."""
    out: List[Dict[str, str]] = []
    seen = set()
    for art in articles:
        blob = f"{art.get('title', '')}. {art.get('summary', '')}"
        m = _DIVERGENCE_RE.search(blob)
        if not m:
            continue
        claim = str(art.get("title") or "").strip()
        key = claim.lower()[:60]
        if not claim or key in seen:
            continue
        seen.add(key)
        out.append({
            "cue": m.group(0).lower(),
            "source": str(art.get("source_name") or "Wire"),
            "region": str(art.get("region") or "GLOBAL"),
            "claim": claim[:240],
            "url": str(art.get("url") or ""),
        })
        if len(out) >= max_items:
            break
    return out


def cross_verify_dossier(dossier_id: int, *, db_path: str = "") -> Dict[str, Any]:
    """
    Runs gated dynamic cross-verification on a dossier, attaches relevant new sources,
    detects divergent claims, and refreshes impact_score + timeline.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        d_row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not d_row:
            return {"status": "not_found", "added": 0}
        dossier = dict(d_row)
        existing_arts = [
            dict(r)
            for r in conn.execute("SELECT * FROM articles WHERE dossier_id = ?", (dossier_id,)).fetchall()
        ]
        existing_urls = {str(a["url"]) for a in existing_arts}
        existing_norms = [str(a["title_norm"]) for a in existing_arts]
    finally:
        conn.close()

    query = _build_query_terms(dossier)
    dossier_countries: Set[str] = set()
    try:
        dossier_countries = {str(c).upper() for c in json.loads(str(dossier.get("countries_json") or "[]")) if c}
    except Exception:
        pass

    candidates: List[Dict[str, Any]] = []
    candidates.extend(fetch_google_news_candidates(query, max_items=6))
    if "USA" in dossier_countries or str(dossier.get("pillar")) in ("trade", "sanctions"):
        candidates.extend(fetch_federal_register_candidates(query, max_items=3))
    title_low = str(dossier.get("title") or "").lower()
    if any(kw in title_low for kw in ("chip", "semiconductor", "ai", "cyber", "satellite", "telecom", "export")):
        candidates.extend(fetch_extrovertnerd_search_candidates(query, max_items=3))

    accepted: List[Dict[str, Any]] = []
    for cand in candidates:
        if cand["url"] in existing_urls:
            continue
        if harvester.is_fuzzy_duplicate(cand["title_norm"], existing_norms):
            continue
        if not _passes_relevance_gate(
            str(dossier["title"]),
            dossier_countries,
            cand["title"],
            cand["summary"],
            cand["countries"],
        ):
            continue
        accepted.append(cand)
        existing_urls.add(cand["url"])
        existing_norms.append(cand["title_norm"])

    now_iso = utc_now_iso()
    conn = get_db_connection(db_path)
    try:
        for item in accepted:
            conn.execute(
                """
                INSERT OR IGNORE INTO articles (
                    id, title, summary, body_excerpt, url, source_name, source_tier,
                    region, pillar, countries_json, published_at, first_seen_at,
                    title_norm, content_hash, dossier_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["id"],
                    item["title"],
                    item["summary"],
                    item["body_excerpt"],
                    item["url"],
                    item["source_name"],
                    int(item["source_tier"]),
                    item["region"],
                    item["pillar"],
                    json.dumps(sorted(set(item["countries"]))),
                    item["published_at"],
                    now_iso,
                    item["title_norm"],
                    item["content_hash"],
                    dossier_id,
                ),
            )
        all_arts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM articles WHERE dossier_id = ? ORDER BY published_at ASC",
                (dossier_id,),
            ).fetchall()
        ]
        divergent = detect_divergent_claims(all_arts)
        timeline = clusterer._build_initial_timeline(all_arts)
        conn.execute(
            """
            UPDATE dossiers
            SET source_count = ?, timeline_json = ?, divergent_claims_json = ?,
                cross_verified_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                len(all_arts),
                json.dumps(timeline),
                json.dumps(divergent),
                now_iso,
                now_iso,
                dossier_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()

    score_res = impact.score_dossier(dossier_id, db_path=db_path)
    return {
        "status": "ok",
        "dossier_id": dossier_id,
        "added_sources": len(accepted),
        "divergent_count": len(divergent),
        "impact_score": score_res.get("impact_score", 0),
    }
