"""
Meridian — Country Exposure Hubs & Multi-Week Developing Story Arcs.

Aggregates pre-computed dossiers, official API facts, and interactive charts
into per-country geopolitical dashboards (/country/{iso3}) and evolving
multi-chapter Story Arcs (/arcs) with zero extra external API calls.
"""

import json
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional, Tuple

import config as _cfg
import db


def _safe_list(raw: Any) -> List[Any]:
    try:
        v = json.loads(str(raw or "[]"))
        return v if isinstance(v, list) else []
    except Exception:
        return []


def get_country_index(*, db_path: str = "", region_filter: str = "") -> List[Dict[str, Any]]:
    """Returns all countries currently tracked in active dossiers, ranked by coverage & impact."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, countries_json, impact_score, event_date, pillar
            FROM dossiers
            WHERE status = 'active'
            """
        ).fetchall()
    finally:
        conn.close()

    stats: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        imp = int(r["impact_score"] or 0)
        ev_dt = str(r["event_date"] or "")
        pillar = str(r["pillar"] or "")
        for iso in set(str(c).upper() for c in _safe_list(r["countries_json"]) if c):
            meta = _cfg.COUNTRY_REGISTRY.get(iso)
            if not meta:
                continue
            reg = str(meta.get("region", "GLOBAL"))
            if region_filter and reg.upper() != region_filter.upper():
                continue
            rec = stats.setdefault(
                iso,
                {
                    "iso3": iso,
                    "name": str(meta["name"]),
                    "region": reg,
                    "currency": str(meta.get("currency", "")),
                    "brief_count": 0,
                    "high_impact_count": 0,
                    "max_impact_score": 0,
                    "latest_event_date": "",
                    "pillars": Counter(),
                },
            )
            rec["brief_count"] += 1
            if imp >= 60:
                rec["high_impact_count"] += 1
            if imp > rec["max_impact_score"]:
                rec["max_impact_score"] = imp
            if ev_dt > rec["latest_event_date"]:
                rec["latest_event_date"] = ev_dt
            if pillar:
                rec["pillars"][pillar] += 1

    out = []
    for rec in stats.values():
        top_pillar = rec["pillars"].most_common(1)[0][0] if rec["pillars"] else "trade"
        out.append({
            "iso3": rec["iso3"],
            "name": rec["name"],
            "region": rec["region"],
            "currency": rec["currency"],
            "brief_count": rec["brief_count"],
            "high_impact_count": rec["high_impact_count"],
            "max_impact_score": rec["max_impact_score"],
            "latest_event_date": rec["latest_event_date"],
            "top_pillar": top_pillar,
        })

    out.sort(key=lambda x: (-x["high_impact_count"], -x["brief_count"], -x["max_impact_score"], x["name"]))
    return out


def get_country_hub(iso3: str, *, db_path: str = "") -> Optional[Dict[str, Any]]:
    """Builds a complete Country Exposure Hub payload for a valid ISO3 code."""
    code = str(iso3 or "").strip().upper()
    meta = _cfg.COUNTRY_REGISTRY.get(code)
    if not meta:
        return None

    c_name = str(meta["name"])
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        all_dossiers = [
            dict(r)
            for r in conn.execute(
                """
                SELECT d.*,
                       (SELECT COUNT(*) FROM dossier_facts f WHERE f.dossier_id = d.id) AS fact_count,
                       (SELECT COUNT(*) FROM dossier_charts c WHERE c.dossier_id = d.id) AS chart_count
                FROM dossiers d
                WHERE d.status = 'active'
                ORDER BY d.impact_score DESC, d.event_date DESC, d.id DESC
                """
            ).fetchall()
        ]

        matched_dossiers: List[Dict[str, Any]] = []
        partner_counts: Counter = Counter()
        pillar_counts: Counter = Counter()
        matched_ids: List[int] = []

        for d in all_dossiers:
            c_list = [str(c).upper() for c in _safe_list(d.get("countries_json")) if c]
            if code not in c_list:
                continue
            did = int(d["id"])
            matched_ids.append(did)
            pillar_counts[str(d["pillar"])] += 1
            for other in c_list:
                if other != code and other in _cfg.COUNTRY_REGISTRY:
                    partner_counts[other] += 1
            imp = int(d.get("impact_score") or 0)
            matched_dossiers.append({
                "id": did,
                "slug": str(d["slug"]),
                "title": str(d["title"]),
                "pillar": str(d["pillar"]),
                "event_date": str(d["event_date"]),
                "countries": c_list,
                "impact_score": imp,
                "impact_tier": "HIGH" if imp >= 60 else ("MEDIUM" if imp >= 35 else "LOW"),
                "source_count": int(d.get("source_count") or 1),
                "fact_count": int(d.get("fact_count") or 0),
                "chart_count": int(d.get("chart_count") or 0),
                "bullets": _safe_list(d.get("brief_bullets_json")),
            })

        # Official facts directly matching country_iso3 OR mentioning country name
        raw_facts = conn.execute(
            """
            SELECT metric_name, metric_value, period, dataset_name, source_url
            FROM dossier_facts
            WHERE country_iso3 = ? OR metric_name LIKE ?
            ORDER BY id DESC
            LIMIT 40
            """,
            (code, f"%{c_name}%"),
        ).fetchall()

        facts_dedup: List[Dict[str, Any]] = []
        seen_metrics = set()
        for f in raw_facts:
            key = str(f["metric_name"])
            if key in seen_metrics:
                continue
            seen_metrics.add(key)
            facts_dedup.append({
                "metric_name": key,
                "metric_value": str(f["metric_value"]),
                "period": str(f["period"]),
                "dataset_name": str(f["dataset_name"]),
                "safe_source_url": db.sanitize_http_url(f["source_url"]),
            })
            if len(facts_dedup) >= 12:
                break

        # Grab up to 2 representative charts from this country's enriched dossiers
        charts: List[Dict[str, Any]] = []
        if matched_ids:
            placeholders = ",".join("?" for _ in matched_ids[:15])
            c_rows = conn.execute(
                f"""
                SELECT * FROM dossier_charts
                WHERE dossier_id IN ({placeholders})
                ORDER BY id DESC
                LIMIT 6
                """,
                tuple(matched_ids[:15]),
            ).fetchall()
            seen_ckeys = set()
            for cr in c_rows:
                ck = str(cr["chart_key"])
                if ck in seen_ckeys:
                    continue
                seen_ckeys.add(ck)
                series = _safe_list(cr["series_json"])
                spec = {
                    "title": str(cr["title"]),
                    "chart_type": str(cr["chart_type"]),
                    "unit": str(cr["unit"]),
                    "event_date": str(cr["event_date"]),
                    "series": series,
                }
                charts.append({
                    "id": int(cr["id"]),
                    "title": str(cr["title"]),
                    "subtitle": str(cr["subtitle"]),
                    "dataset_name": str(cr["dataset_name"]),
                    "safe_source_url": db.sanitize_http_url(cr["source_url"]),
                    "spec_json": json.dumps(spec),
                })
                if len(charts) >= 2:
                    break
    finally:
        conn.close()

    top_partners = [
        {
            "iso3": p_iso,
            "name": str(_cfg.COUNTRY_REGISTRY[p_iso]["name"]),
            "shared_briefs": cnt,
        }
        for p_iso, cnt in partner_counts.most_common(8)
    ]

    return {
        "iso3": code,
        "name": c_name,
        "region": str(meta.get("region", "GLOBAL")),
        "currency": str(meta.get("currency", "")),
        "brief_count": len(matched_dossiers),
        "pillar_counts": dict(pillar_counts),
        "top_partners": top_partners,
        "facts": facts_dedup,
        "charts": charts,
        "dossiers": matched_dossiers[:20],
    }


def get_story_arcs(*, db_path: str = "", min_chapters: int = 2, limit: int = 20) -> List[Dict[str, Any]]:
    """
    Groups related active dossiers across time into evolving multi-chapter Story Arcs
    keyed by (pillar, top bilateral country pair or primary country).
    """
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, slug, title, pillar, region, countries_json, event_date,
                       impact_score, source_count, brief_bullets_json
                FROM dossiers
                WHERE status = 'active'
                ORDER BY event_date DESC, impact_score DESC
                LIMIT 250
                """
            ).fetchall()
        ]
    finally:
        conn.close()

    buckets: Dict[Tuple[str, Tuple[str, ...]], List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        pillar = str(r["pillar"])
        c_list = sorted(set(str(c).upper() for c in _safe_list(r["countries_json"]) if c in _cfg.COUNTRY_REGISTRY))
        if not c_list:
            continue
        # Prioritize major powers in the pair key so bilateral sagas group cleanly
        ordered_c = sorted(c_list, key=lambda c: (0 if c in _cfg.MAJOR_POWERS else 1, c))
        key_countries = tuple(sorted(ordered_c[:2]))
        buckets[(pillar, key_countries)].append(r)

    arcs: List[Dict[str, Any]] = []
    for (pillar, key_countries), members in buckets.items():
        if len(members) < min_chapters:
            continue
        members_sorted = sorted(members, key=lambda m: (str(m["event_date"]), int(m["id"])))
        c_names = [str(_cfg.COUNTRY_REGISTRY[c]["name"]) for c in key_countries]
        pillar_short = str(_cfg.PILLARS.get(pillar, {}).get("short", pillar.title()))
        arc_title = f"{' – '.join(c_names)}: {pillar_short}"
        max_imp = max(int(m.get("impact_score") or 0) for m in members_sorted)
        total_sources = sum(int(m.get("source_count") or 1) for m in members_sorted)
        start_dt = str(members_sorted[0]["event_date"])
        end_dt = str(members_sorted[-1]["event_date"])

        chapters = []
        for m in reversed(members_sorted[-8:]):
            bullets = _safe_list(m.get("brief_bullets_json"))
            chapters.append({
                "slug": str(m["slug"]),
                "title": str(m["title"]),
                "event_date": str(m["event_date"]),
                "impact_score": int(m.get("impact_score") or 0),
                "source_count": int(m.get("source_count") or 1),
                "summary": str(bullets[0]) if bullets else "",
            })

        arcs.append({
            "arc_id": f"{pillar}-{'-'.join(c.lower() for c in key_countries)}",
            "title": arc_title,
            "pillar": pillar,
            "pillar_short": pillar_short,
            "countries": list(key_countries),
            "chapter_count": len(members_sorted),
            "max_impact_score": max_imp,
            "total_sources": total_sources,
            "start_date": start_dt,
            "end_date": end_dt,
            "chapters": chapters,
        })

    arcs.sort(key=lambda a: (a["max_impact_score"], a["chapter_count"], a["end_date"]), reverse=True)
    return arcs[:limit]


_REGION_DISPLAY = {
    "INDO_PACIFIC": "Indo-Pacific",
    "US": "United States",
    "EU": "Europe",
    "MENA": "Middle East",
    "EURASIA": "Eurasia",
    "AMERICAS": "Americas",
    "AFRICA": "Africa",
}


def get_region_summary(*, db_path: str = "") -> List[Dict[str, Any]]:
    """Returns active geopolitical theaters with brief counts and peak impact score."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT region, regions_json, impact_score FROM dossiers WHERE status = 'active'"
        ).fetchall()
    finally:
        conn.close()

    stats: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        imp = int(r["impact_score"] or 0)
        regs = set(str(x).upper() for x in _safe_list(r["regions_json"]) if x)
        primary = str(r["region"] or "").upper()
        if primary:
            regs.add(primary)
        for reg in regs:
            if reg not in _REGION_DISPLAY:
                continue
            rec = stats.setdefault(reg, {"code": reg, "label": _REGION_DISPLAY[reg], "brief_count": 0, "max_impact": 0})
            rec["brief_count"] += 1
            if imp > rec["max_impact"]:
                rec["max_impact"] = imp

    out = list(stats.values())
    out.sort(key=lambda x: (-x["brief_count"], -x["max_impact"], x["label"]))
    return out


def find_parent_arc_for_dossier(slug: str, *, db_path: str = "") -> Optional[Dict[str, Any]]:
    """Returns the multi-chapter Story Arc containing `slug`, if any."""
    if not slug:
        return None
    for arc in get_story_arcs(db_path=db_path, min_chapters=2, limit=30):
        if any(ch["slug"] == slug for ch in arc.get("chapters") or []):
            return arc
    return None
