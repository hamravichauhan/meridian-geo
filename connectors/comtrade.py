"""
UN Comtrade Public Preview API Connector (Zero Subscription Key).
Fetches official bilateral merchandise trade (imports, exports, total) between two countries.
"""

from typing import Any, Dict, List

import config as _cfg
from connectors import fetch_json_cached, format_usd


def fetch_bilateral_trade(
    reporter_iso3: str,
    partner_iso3: str,
    *,
    periods: str = "2020,2021,2022,2023,2024",
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Fetches official annual TOTAL merchandise imports & exports between reporter and partner.
    """
    rep_meta = _cfg.COUNTRY_REGISTRY.get(reporter_iso3.upper())
    part_meta = _cfg.COUNTRY_REGISTRY.get(partner_iso3.upper())
    if not rep_meta or not part_meta:
        return {"facts": [], "series": [], "source_url": "", "dataset_name": "UN Comtrade"}

    rep_code = str(rep_meta.get("comtrade", ""))
    part_code = str(part_meta.get("comtrade", ""))
    if not rep_code or not part_code:
        return {"facts": [], "series": [], "source_url": "", "dataset_name": "UN Comtrade"}

    url = (
        "https://comtradeapi.un.org/public/v1/preview/C/A/HS"
        f"?reporterCode={rep_code}&partnerCode={part_code}&cmdCode=TOTAL&period={periods}"
    )
    payload = fetch_json_cached(
        "comtrade",
        url,
        {"rep": rep_code, "part": part_code, "periods": periods},
        ttl_hours=72,
        timeout=14,
        db_path=db_path,
    )
    rows = (payload or {}).get("data", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list) or not rows:
        return {"facts": [], "series": [], "source_url": url, "dataset_name": "UN Comtrade"}

    exports_by_yr: Dict[str, float] = {}
    imports_by_yr: Dict[str, float] = {}

    for r in rows:
        if not isinstance(r, dict):
            continue
        yr = str(r.get("period") or r.get("refYear") or "").strip()
        flow = str(r.get("flowCode") or "").upper()
        val = r.get("primaryValue")
        if not yr.isdigit() or val is None:
            continue
        try:
            fval = float(val)
        except (TypeError, ValueError):
            continue
        if flow == "X":
            exports_by_yr[yr] = max(exports_by_yr.get(yr, 0.0), fval)
        elif flow == "M":
            imports_by_yr[yr] = max(imports_by_yr.get(yr, 0.0), fval)

    all_years = sorted(set(exports_by_yr.keys()) | set(imports_by_yr.keys()))
    if not all_years:
        return {"facts": [], "series": [], "source_url": url, "dataset_name": "UN Comtrade"}

    rep_name = str(rep_meta["name"])
    part_name = str(part_meta["name"])
    latest_yr = all_years[-1]
    latest_exp = exports_by_yr.get(latest_yr, 0.0)
    latest_imp = imports_by_yr.get(latest_yr, 0.0)
    latest_tot = latest_exp + latest_imp

    facts: List[Dict[str, Any]] = []
    if latest_tot > 0:
        facts.append({
            "metric_name": f"{rep_name}–{part_name} Bilateral Goods Trade",
            "metric_value": format_usd(latest_tot),
            "raw_value": round(latest_tot, 2),
            "unit": "USD",
            "period": latest_yr,
            "country_iso3": reporter_iso3.upper(),
            "dataset_name": "UN Comtrade",
            "source_url": "https://comtradeplus.un.org/",
        })
    if latest_exp > 0:
        facts.append({
            "metric_name": f"{rep_name} Exports to {part_name}",
            "metric_value": format_usd(latest_exp),
            "raw_value": round(latest_exp, 2),
            "unit": "USD",
            "period": latest_yr,
            "country_iso3": reporter_iso3.upper(),
            "dataset_name": "UN Comtrade",
            "source_url": "https://comtradeplus.un.org/",
        })
    if latest_imp > 0:
        facts.append({
            "metric_name": f"{rep_name} Imports from {part_name}",
            "metric_value": format_usd(latest_imp),
            "raw_value": round(latest_imp, 2),
            "unit": "USD",
            "period": latest_yr,
            "country_iso3": reporter_iso3.upper(),
            "dataset_name": "UN Comtrade",
            "source_url": "https://comtradeplus.un.org/",
        })

    # Express chart series in USD Billions for clean axis ticks
    series = [
        {
            "name": f"{rep_name} Exports to {part_name}",
            "points": [{"x": yr, "y": round(exports_by_yr.get(yr, 0.0) / 1e9, 2)} for yr in all_years],
        },
        {
            "name": f"{rep_name} Imports from {part_name}",
            "points": [{"x": yr, "y": round(imports_by_yr.get(yr, 0.0) / 1e9, 2)} for yr in all_years],
        },
    ]

    return {
        "facts": facts,
        "series": series,
        "unit": "USD Billions",
        "title": f"{rep_name}–{part_name} Bilateral Merchandise Trade",
        "dataset_name": "UN Comtrade",
        "source_url": "https://comtradeplus.un.org/",
    }
