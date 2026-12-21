"""
Meridian — Local TF-IDF + Entity + Time-Window Event Clusterer into Dossiers.

Runs with pure Python + standard library math (zero heavy ML dependencies, <5 MB RAM)
so it stays fast and deterministic on a 2 vCPU Hugging Face CPU Space.
"""

import json
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from db import get_db_connection, init_db, utc_now_iso

_CLUSTER_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "had",
    "was", "were", "are", "not", "but", "they", "their", "them", "been", "will",
    "would", "could", "should", "into", "over", "after", "before", "about",
    "under", "between", "through", "during", "while", "where", "which", "when",
    "what", "says", "said", "report", "reports", "news", "amid", "new", "more",
    "than", "also", "some", "other", "such", "only", "first", "last", "year",
    "years", "month", "months", "week", "weeks", "day", "days", "official",
    "officials", "government", "minister", "ministry", "statement", "according",
})


def _parse_iso_dt(raw: str) -> datetime:
    s = str(raw or "").strip()
    if not s:
        return datetime.now(timezone.utc)
    if len(s) == 10 and s[4:5] == "-":
        s = f"{s}T00:00:00+00:00"
    elif s.endswith("Z"):
        s = f"{s[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def _tokenize(text: str) -> List[str]:
    tokens = re.findall(r"[a-z0-9]{3,}", str(text or "").lower())
    return [t for t in tokens if t not in _CLUSTER_STOPWORDS and not t.isdigit()]


def _compute_tfidf_vectors(docs: Sequence[str]) -> List[Dict[str, float]]:
    """Computes L2-normalized TF-IDF sparse vectors for a list of documents."""
    n_docs = len(docs)
    if n_docs == 0:
        return []

    tokenized = [_tokenize(d) for d in docs]
    df: Counter = Counter()
    for toks in tokenized:
        for t in set(toks):
            df[t] += 1

    vectors: List[Dict[str, float]] = []
    for toks in tokenized:
        if not toks:
            vectors.append({})
            continue
        tf = Counter(toks)
        vec: Dict[str, float] = {}
        norm_sq = 0.0
        for term, cnt in tf.items():
            # Smooth IDF so small corpora (2-10 docs) still preserve strong overlap signal
            idf = math.log((n_docs + 1.0) / (df[term] + 1.0)) + 1.0
            w = (1.0 + math.log(cnt)) * idf
            vec[term] = w
            norm_sq += w * w
        norm = math.sqrt(norm_sq) or 1.0
        vectors.append({k: v / norm for k, v in vec.items()})
    return vectors


def _cosine_sim(v1: Dict[str, float], v2: Dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    return sum(val * v2.get(term, 0.0) for term, val in v1.items())


def _make_slug(title: str, event_date: str, existing_slugs: Set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", str(title or "brief").lower()).strip("-")
    base = "-".join(base.split("-")[:8]) or "geopolitical-brief"
    date_part = (event_date or "")[:10]
    candidate = f"{base}-{date_part}" if date_part else base
    if candidate not in existing_slugs:
        existing_slugs.add(candidate)
        return candidate
    idx = 2
    while f"{candidate}-{idx}" in existing_slugs:
        idx += 1
    final = f"{candidate}-{idx}"
    existing_slugs.add(final)
    return final


def _parse_countries_json(raw: Any) -> Set[str]:
    if isinstance(raw, (list, set, tuple)):
        return {str(c) for c in raw if c}
    try:
        val = json.loads(str(raw or "[]"))
        if isinstance(val, list):
            return {str(c) for c in val if c}
    except Exception:
        pass
    return set()


def _articles_match(
    vec_a: Dict[str, float],
    vec_b: Dict[str, float],
    countries_a: Set[str],
    countries_b: Set[str],
    pillar_a: str,
    pillar_b: str,
    dt_a: datetime,
    dt_b: datetime,
    window_days: int = 7,
) -> bool:
    if abs((dt_a - dt_b).total_seconds()) > window_days * 86400:
        return False
    sim = _cosine_sim(vec_a, vec_b)
    if sim >= 0.30:
        return True
    shared_countries = countries_a & countries_b
    if len(shared_countries) >= 2 and pillar_a == pillar_b and sim >= 0.12:
        return True
    if shared_countries and pillar_a == pillar_b and sim >= 0.16:
        return True
    return False


def _build_initial_timeline(articles: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    ordered = sorted(articles, key=lambda a: str(a.get("published_at", "")))
    timeline = []
    for art in ordered[:12]:
        timeline.append({
            "date": str(art.get("published_at", ""))[:10],
            "timestamp": str(art.get("published_at", "")),
            "source": str(art.get("source_name", "Wire")),
            "source_tier": int(art.get("source_tier", 2)),
            "headline": str(art.get("title", "")),
            "url": str(art.get("url", "")),
        })
    return timeline


def _build_baseline_bullets(articles: Sequence[Dict[str, Any]]) -> List[str]:
    """Deterministic fallback bullets straight from ingested summaries (zero invention)."""
    ordered = sorted(articles, key=lambda a: (int(a.get("source_tier", 2)), str(a.get("published_at", ""))))
    bullets: List[str] = []
    seen: Set[str] = set()
    for art in ordered:
        text = str(art.get("summary") or art.get("title") or "").strip()
        if not text:
            continue
        # Take first clean sentence
        first_sent = re.split(r"(?<=[.!?])\s+", text)[0].strip()
        if len(first_sent) < 20:
            first_sent = str(art.get("title", "")).strip()
        key = first_sent.lower()[:60]
        if key not in seen:
            seen.add(key)
            bullets.append(first_sent[:260])
        if len(bullets) >= 4:
            break
    return bullets


def cluster_articles_into_dossiers(
    *,
    db_path: str = "",
    window_days: int = 7,
    min_cluster_size: int = 1,
) -> Dict[str, int]:
    """
    Clusters unlinked articles into existing active dossiers or creates new dossiers
    using local TF-IDF cosine similarity + ISO3 country overlap + time window.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    now_iso = utc_now_iso()
    cutoff_iso = (datetime.now(timezone.utc) - timedelta(days=window_days + 2)).isoformat()

    created_dossiers = 0
    attached_articles = 0
    try:
        unlinked_rows = conn.execute(
            """
            SELECT id, title, summary, url, source_name, source_tier, region,
                   pillar, countries_json, published_at
            FROM articles
            WHERE dossier_id IS NULL
            ORDER BY published_at ASC
            """
        ).fetchall()
        if not unlinked_rows:
            return {"created_dossiers": 0, "attached_articles": 0, "unlinked_processed": 0}

        active_dossiers = conn.execute(
            """
            SELECT id, slug, title, pillar, region, countries_json, event_date, source_count
            FROM dossiers
            WHERE status = 'active' AND updated_at >= ?
            ORDER BY updated_at DESC
            """,
            (cutoff_iso,),
        ).fetchall()

        existing_slugs = {
            str(r[0]) for r in conn.execute("SELECT slug FROM dossiers").fetchall()
        }

        unlinked = [dict(r) for r in unlinked_rows]
        dossiers_list = [dict(r) for r in active_dossiers]

        # Build joint corpus for consistent IDF across active dossiers + unlinked articles
        corpus_docs: List[str] = []
        for d in dossiers_list:
            corpus_docs.append(f"{d['title']} {d['pillar']}")
        for a in unlinked:
            corpus_docs.append(f"{a['title']} {a['summary']}")

        vectors = _compute_tfidf_vectors(corpus_docs)
        dossier_vecs = vectors[: len(dossiers_list)]
        article_vecs = vectors[len(dossiers_list) :]

        dossier_meta = [
            {
                "id": int(d["id"]),
                "vec": dossier_vecs[i],
                "countries": _parse_countries_json(d["countries_json"]),
                "pillar": str(d["pillar"]),
                "dt": _parse_iso_dt(d["event_date"]),
            }
            for i, d in enumerate(dossiers_list)
        ]

        # Step 1: Try attaching each unlinked article to an existing active dossier
        remaining_indices: List[int] = []
        updated_dossier_ids: Set[int] = set()

        for idx, art in enumerate(unlinked):
            a_vec = article_vecs[idx]
            a_countries = _parse_countries_json(art["countries_json"])
            a_pillar = str(art["pillar"])
            a_dt = _parse_iso_dt(art["published_at"])

            best_did: Optional[int] = None
            best_sim = -1.0
            for dm in dossier_meta:
                if _articles_match(
                    a_vec,
                    dm["vec"],
                    a_countries,
                    dm["countries"],
                    a_pillar,
                    dm["pillar"],
                    a_dt,
                    dm["dt"],
                    window_days=window_days,
                ):
                    sim = _cosine_sim(a_vec, dm["vec"])
                    if sim > best_sim:
                        best_sim = sim
                        best_did = dm["id"]

            if best_did is not None:
                conn.execute(
                    "UPDATE articles SET dossier_id = ? WHERE id = ?",
                    (best_did, art["id"]),
                )
                updated_dossier_ids.add(best_did)
                attached_articles += 1
            else:
                remaining_indices.append(idx)

        # Step 2: Cluster remaining unlinked articles among themselves (greedy connected components)
        clusters: List[List[int]] = []
        for idx in remaining_indices:
            a_vec = article_vecs[idx]
            a_countries = _parse_countries_json(unlinked[idx]["countries_json"])
            a_pillar = str(unlinked[idx]["pillar"])
            a_dt = _parse_iso_dt(unlinked[idx]["published_at"])

            placed = False
            for cl in clusters:
                for member_idx in cl:
                    m = unlinked[member_idx]
                    if _articles_match(
                        a_vec,
                        article_vecs[member_idx],
                        a_countries,
                        _parse_countries_json(m["countries_json"]),
                        a_pillar,
                        str(m["pillar"]),
                        a_dt,
                        _parse_iso_dt(m["published_at"]),
                        window_days=window_days,
                    ):
                        cl.append(idx)
                        placed = True
                        break
                if placed:
                    break
            if not placed:
                clusters.append([idx])

        # Step 3: Materialize new dossiers
        for cl in clusters:
            if len(cl) < min_cluster_size:
                continue
            members = [unlinked[i] for i in cl]
            # Pick crisp, readable representative headline (prefer 45-115 char clean titles over bloated bureaucratic ones)
            def _headline_rank(m: Dict[str, Any]) -> Tuple[int, int, int]:
                t = str(m.get("title") or "").strip()
                t_len = len(t)
                bureaucratic = 1 if (t_len > 125 or ":" in t[:24] and t_len > 95) else 0
                ideal_dist = abs(t_len - 82)
                # Prefer clean non-bureaucratic headline first, then Tier-1 official, then closest to ~82 chars
                return (bureaucratic, int(m["source_tier"]) if bureaucratic == 0 else 2, ideal_dist)

            rep = sorted(members, key=_headline_rank)[0]
            pillar_counts = Counter(str(m["pillar"]) for m in members)
            pillar = pillar_counts.most_common(1)[0][0]
            region_counts = Counter(str(m["region"]) for m in members if str(m["region"]) != "GLOBAL")
            region = region_counts.most_common(1)[0][0] if region_counts else "GLOBAL"

            merged_countries: Set[str] = set()
            for m in members:
                merged_countries |= _parse_countries_json(m["countries_json"])
            countries_sorted = sorted(merged_countries)

            event_date = min(str(m["published_at"])[:10] for m in members if m.get("published_at")) or now_iso[:10]
            slug = _make_slug(str(rep["title"]), event_date, existing_slugs)
            timeline = _build_initial_timeline(members)
            bullets = _build_baseline_bullets(members)

            cur = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    brief_bullets_json, timeline_json, synthesis_mode, verification_status,
                    source_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, 'deterministic', 'verified', ?, ?, ?)
                """,
                (
                    slug,
                    str(rep["title"]),
                    pillar,
                    region,
                    json.dumps(countries_sorted),
                    event_date,
                    json.dumps(bullets),
                    json.dumps(timeline),
                    len(members),
                    now_iso,
                    now_iso,
                ),
            )
            new_did = int(cur.lastrowid)
            for m in members:
                conn.execute(
                    "UPDATE articles SET dossier_id = ? WHERE id = ?",
                    (new_did, m["id"]),
                )
            created_dossiers += 1
            attached_articles += len(members)

        # Step 4: Refresh source_count, countries_json, and timeline on existing dossiers that gained articles
        for did in updated_dossier_ids:
            d_arts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT title, summary, url, source_name, source_tier, countries_json, published_at
                    FROM articles WHERE dossier_id = ? ORDER BY published_at ASC
                    """,
                    (did,),
                ).fetchall()
            ]
            merged_c: Set[str] = set()
            for a in d_arts:
                merged_c |= _parse_countries_json(a["countries_json"])
            conn.execute(
                """
                UPDATE dossiers
                SET source_count = ?, countries_json = ?, timeline_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    len(d_arts),
                    json.dumps(sorted(merged_c)),
                    json.dumps(_build_initial_timeline(d_arts)),
                    now_iso,
                    did,
                ),
            )

        conn.commit()
        touched_ids = list(updated_dossier_ids)
    finally:
        conn.close()

    # Recompute deterministic World Impact Score for all created/updated dossiers
    try:
        import impact as _impact
        conn2 = get_db_connection(db_path)
        try:
            recent_ids = [
                int(r["id"])
                for r in conn2.execute(
                    "SELECT id FROM dossiers WHERE impact_score = 0 OR id IN ({})".format(
                        ",".join("?" for _ in touched_ids) if touched_ids else "SELECT -1"
                    ),
                    tuple(touched_ids),
                ).fetchall()
            ]
        finally:
            conn2.close()
        for did in recent_ids:
            _impact.score_dossier(did, db_path=db_path)
    except Exception:
        pass

    return {
        "created_dossiers": created_dossiers,
        "attached_articles": attached_articles,
        "unlinked_processed": len(unlinked),
    }
