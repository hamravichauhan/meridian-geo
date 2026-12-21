"""
Meridian — Deterministic World Impact Scorer (0–100, Zero LLM Cost).

Scores every clustered geopolitical dossier across 4 transparent 25-point axes:
1. Region-Independent Corroboration (0–25): distinct publishers + distinct regions
2. Tier-1 Official Primary Source (0–25): UN, WTO, Fed, ECB, IAEA, EU Council, Federal Register, OFAC
3. Major Economy or Maritime/Energy Chokepoint (0–25)
4. Hard Policy / Shock Action (0–25): tariffs, sanctions, export bans, rate decisions, outages, clashes
"""

import json
import re
from typing import Any, Dict, List, Sequence, Set

import config as _cfg
from db import get_db_connection, init_db

_HARD_SHOCK_RE = re.compile(
    r"\b("
    r"tariff|tariffs|additional\s+duties|sanction|sanctions|embargo|export\s+control|export\s+ban|chip\s+ban|"
    r"interest\s+rate|rate\s+hike|rate\s+cut|sovereign\s+default|debt\s+crisis|bailout|"
    r"oil\s+cut|opec\+?|pipeline\s+(?:attack|outage|halt|sabotage)|lng\s+ban|"
    r"missile|airstrike|blockade|seize[ds]?|tanker\s+attack|ships?\s+attacked|shipping\s+security|"
    r"border\s+clash|ceasefire|accession\s+negotiations|free\s+trade\s+agreement|"
    r"executive\s+order|emergency\s+duty|trade\s+war|retaliatory|asset\s+freeze|"
    r"nuclear|enrichment|security\s+pact|defense\s+pact|defence\s+pact|arms\s+deal"
    r")\b",
    re.IGNORECASE,
)

_ROUTINE_RENEWAL_RE = re.compile(
    r"\b(upholds\s+restrictive\s+measures\s+for\s+another\s+year|extends\s+restrictive\s+measures\s+for\s+another\s+year|"
    r"renew[sd]?\s+for\s+another\s+year|enforcement\s+action\s+with\s+former\s+employee)\b",
    re.IGNORECASE,
)

_MODERATE_ACTION_RE = re.compile(
    r"\b("
    r"trade\s+talks|negotiation|agreement|treaty|bilateral|summit|ministry|policy|"
    r"supply\s+chain|investment|semiconductor|energy\s+deal|defence\s+production|"
    r"defense\s+production|maritime|shipping|currency|inflation|gdp"
    r")\b",
    re.IGNORECASE,
)


def _parse_json_list(raw: Any) -> List[str]:
    if isinstance(raw, (list, tuple, set)):
        return [str(x) for x in raw if x]
    try:
        v = json.loads(str(raw or "[]"))
        return [str(x) for x in v if x] if isinstance(v, list) else []
    except Exception:
        return []


def compute_dossier_impact(
    dossier: Dict[str, Any],
    articles: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """Computes a transparent 0–100 world impact score + breakdown."""
    distinct_sources: Set[str] = set()
    distinct_regions: Set[str] = set()
    tier1_count = 0
    text_parts: List[str] = [str(dossier.get("title") or "")]

    for art in articles:
        src = str(art.get("source_name") or "").strip()
        if src:
            distinct_sources.add(src.lower())
        reg = str(art.get("region") or "").strip().upper()
        if reg and reg != "GLOBAL":
            distinct_regions.add(reg)
        if int(art.get("source_tier", 2)) == 1:
            tier1_count += 1
        text_parts.append(str(art.get("title") or ""))
        text_parts.append(str(art.get("summary") or "")[:240])

    blob = " ".join(text_parts).lower()
    countries = set(_parse_json_list(dossier.get("countries_json")))

    # Axis 1: Region-Independent Corroboration (0–25)
    n_src = max(len(distinct_sources), int(dossier.get("source_count") or 0))
    n_reg = len(distinct_regions)
    if n_src >= 4 or (n_src >= 3 and n_reg >= 2):
        corrob = 25
    elif n_src == 3 or (n_src == 2 and n_reg >= 2):
        corrob = 20
    elif n_src == 2:
        corrob = 14
    else:
        corrob = 5

    # Axis 2: Tier-1 Official Primary Source (0–25)
    if tier1_count >= 2:
        official = 25
    elif tier1_count == 1:
        official = 20
    else:
        official = 0

    # Axis 3: Major Economy / Maritime Chokepoint Weight (0–25)
    major_hits = len(countries & _cfg.MAJOR_POWERS)
    choke_hits = sum(1 for cp in _cfg.CHOKEPOINTS if cp in blob)
    if any(k in blob for k in ("gulf shipping", "persian gulf", "arabian sea", "ships attacked")):
        choke_hits += 1
    geo_weight = min(25, major_hits * 10 + choke_hits * 15)

    # Axis 4: Hard Policy / Shock Action (0–25)
    hard_hits = len(set(m.group(0).lower() for m in _HARD_SHOCK_RE.finditer(blob)))
    mod_hits = len(set(m.group(0).lower() for m in _MODERATE_ACTION_RE.finditer(blob)))
    if hard_hits >= 2:
        shock = 25
    elif hard_hits == 1:
        shock = 18
    elif mod_hits >= 2:
        shock = 12
    elif mod_hits == 1:
        shock = 7
    else:
        shock = 3

    total = max(0, min(100, corrob + official + geo_weight + shock))
    # Cap routine 1-year minor-country sanction renewals (e.g. EU Council routine renewal on non-G20)
    # so they never outrank live maritime attacks, G20 trade deals, or multi-region crises.
    if _ROUTINE_RENEWAL_RE.search(blob) and major_hits <= 1 and choke_hits == 0:
        total = min(total, 52)
    tier = "HIGH" if total >= 60 else ("MEDIUM" if total >= 35 else "LOW")

    return {
        "impact_score": total,
        "tier": tier,
        "regions": sorted(distinct_regions),
        "independent_sources": n_src,
        "tier1_count": tier1_count,
        "breakdown": {
            "corroboration": corrob,
            "official": official,
            "geo_weight": geo_weight,
            "shock": shock,
        },
    }


def score_dossier(dossier_id: int, *, db_path: str = "") -> Dict[str, Any]:
    """Computes and persists `impact_score`, `impact_breakdown_json`, and `regions_json`."""
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        d_row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not d_row:
            return {"status": "not_found", "dossier_id": dossier_id}
        arts = [
            dict(r)
            for r in conn.execute(
                "SELECT title, summary, source_name, source_tier, region FROM articles WHERE dossier_id = ?",
                (dossier_id,),
            ).fetchall()
        ]
        res = compute_dossier_impact(dict(d_row), arts)
        conn.execute(
            """
            UPDATE dossiers
            SET impact_score = ?, impact_breakdown_json = ?, regions_json = ?
            WHERE id = ?
            """,
            (
                res["impact_score"],
                json.dumps(res["breakdown"]),
                json.dumps(res["regions"]),
                dossier_id,
            ),
        )
        conn.commit()
        return {"status": "ok", "dossier_id": dossier_id, **res}
    finally:
        conn.close()


def score_all_active_dossiers(*, db_path: str = "") -> int:
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        ids = [int(r["id"]) for r in conn.execute("SELECT id FROM dossiers WHERE status = 'active'").fetchall()]
    finally:
        conn.close()
    for did in ids:
        score_dossier(did, db_path=db_path)
    return len(ids)
