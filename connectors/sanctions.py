"""
Sanctions Connectors (Zero API Key):
1. OpenSanctions Consolidated Bulk Index (OFAC + EU + UN + UK HMT freshness & counts)
2. US Treasury OFAC Sanctions List Service (SLS) SDN CSV country/program counts
"""

import csv
import io
from typing import Any, Dict, List, Sequence

import requests

import config as _cfg
from connectors import cache_get, cache_set, fetch_json_cached, make_cache_key
from db import safe_http_request

OPENSANCTIONS_INDEX_URL = "https://data.opensanctions.org/datasets/latest/sanctions/index.json"
OFAC_SDN_CSV_URL = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/SDN.CSV"

# Map ISO3 -> OFAC SDN program/keyword tokens
_OFAC_PROGRAM_HINTS: Dict[str, Sequence[str]] = {
    "RUS": ("RUSSIA", "UKRAINE-EO"),
    "IRN": ("IRAN", "IFSR", "IRGC"),
    "CHN": ("CMIC", "HK-EO", "CHINA"),
    "PRK": ("DPRK", "NORTH KOREA"),
    "SYR": ("SYRIA",),
    "VEN": ("VENEZUELA",),
    "BLR": ("BELARUS",),
    "MMR": ("BURMA", "MYANMAR"),
}


def parse_ofac_sdn_counts(csv_text: str, iso_codes: Sequence[str]) -> Dict[str, int]:
    """Counts active OFAC SDN rows mentioning program/country hints for given ISO3 codes."""
    counts: Dict[str, int] = {iso: 0 for iso in iso_codes if iso in _OFAC_PROGRAM_HINTS}
    if not counts:
        return {}
    reader = csv.reader(io.StringIO(csv_text))
    for row in reader:
        if len(row) < 4:
            continue
        program_blob = f"{row[3]} {row[-1]}".upper()
        for iso in counts:
            if any(tok in program_blob for tok in _OFAC_PROGRAM_HINTS[iso]):
                counts[iso] += 1
    return counts


def fetch_sanctions_snapshot(
    countries: Sequence[str],
    *,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Fetches OpenSanctions consolidated index metadata + OFAC SDN program counts for matched countries.
    """
    facts: List[Dict[str, Any]] = []
    iso_list = [c.upper() for c in countries if c]

    # 1. OpenSanctions Consolidated Index
    idx_data = fetch_json_cached(
        "opensanctions_index",
        OPENSANCTIONS_INDEX_URL,
        {"dataset": "sanctions"},
        ttl_hours=24,
        timeout=10,
        db_path=db_path,
    )
    if isinstance(idx_data, dict):
        target_count = idx_data.get("target_count") or idx_data.get("entity_count")
        updated_at = str(idx_data.get("updated_at") or "")[:10] or "current"
        if target_count is not None:
            try:
                tc_int = int(target_count)
                facts.append({
                    "metric_name": "Global Consolidated Sanctioned Entities (OFAC/EU/UN/UK)",
                    "metric_value": f"{tc_int:,}",
                    "raw_value": float(tc_int),
                    "unit": "entities",
                    "period": updated_at,
                    "country_iso3": "",
                    "dataset_name": "OpenSanctions Consolidated",
                    "source_url": "https://www.opensanctions.org/datasets/sanctions/",
                })
            except (TypeError, ValueError):
                pass

    # 2. OFAC SDN Program Counts for relevant countries
    relevant = [iso for iso in iso_list if iso in _OFAC_PROGRAM_HINTS]
    if relevant:
        ckey = make_cache_key("ofac_sdn_counts", {"iso": sorted(relevant)})
        cached = cache_get(ckey, db_path=db_path)
        counts: Dict[str, int] = {}
        if cached is not None and isinstance(cached[0], dict):
            counts = {str(k): int(v) for k, v in cached[0].items()}
        else:
            try:
                resp = safe_http_request(
                    requests.get,
                    OFAC_SDN_CSV_URL,
                    max_redirects=3,
                    max_bytes=16 * 1024 * 1024,
                    headers={"User-Agent": _cfg.USER_AGENT},
                    timeout=15,
                )
                if resp.status_code == 200 and resp.content:
                    counts = parse_ofac_sdn_counts(
                        resp.content.decode("utf-8", errors="replace"),
                        relevant,
                    )
                    cache_set(ckey, "ofac_sdn_counts", counts, OFAC_SDN_CSV_URL, ttl_hours=24, db_path=db_path)
            except Exception:
                counts = {}

        for iso, cnt in counts.items():
            if cnt > 0:
                c_name = str(_cfg.COUNTRY_REGISTRY.get(iso, {}).get("name", iso))
                facts.append({
                    "metric_name": f"US OFAC SDN Active Designations ({c_name} Programs)",
                    "metric_value": f"{cnt:,}",
                    "raw_value": float(cnt),
                    "unit": "designations",
                    "period": "Live",
                    "country_iso3": iso,
                    "dataset_name": "US Treasury OFAC SDN",
                    "source_url": "https://sanctionssearch.ofac.treas.gov/",
                })

    return {
        "facts": facts,
        "dataset_name": "US Treasury OFAC & OpenSanctions",
        "source_url": "https://www.opensanctions.org/datasets/sanctions/",
    }
