"""
IMF DataMapper API v1 Connector (Zero API Key).
Uses honest Meridian/1.0 User-Agent (verified 200 OK in Phase 0).
"""

from typing import Any, Dict, List, Sequence

import config as _cfg
from connectors import fetch_json_cached, format_pct

IMF_INDICATORS: Dict[str, Dict[str, str]] = {
    "NGDP_RPCH": {"name": "Real GDP Growth (%)", "unit": "%"},
    "PCPIPCH": {"name": "Inflation Rate (Avg CPI %)", "unit": "%"},
    "GGXWDG_NGDP": {"name": "General Govt Gross Debt (% of GDP)", "unit": "%"},
    "BCA_NGDPD": {"name": "Current Account Balance (% of GDP)", "unit": "%"},
}

_IMF_ISO_MAP = {"EUR": "EURO"}


def _to_imf_iso(iso3: str) -> str:
    return _IMF_ISO_MAP.get(iso3.upper(), iso3.upper())


def fetch_imf_indicator(
    countries: Sequence[str],
    indicator: str,
    *,
    start_year: int = 2021,
    end_year: int = 2027,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Fetches IMF DataMapper indicator for up to 4 ISO3 countries (includes WEO forecasts).
    """
    iso_list = [c.upper() for c in countries if c][:4]
    if not iso_list or indicator not in IMF_INDICATORS:
        return {"facts": [], "series": [], "source_url": "", "dataset_name": "IMF WEO DataMapper"}

    imf_codes = "/".join(_to_imf_iso(c) for c in iso_list)
    url = f"https://www.imf.org/external/datamapper/api/v1/{indicator}/{imf_codes}"
    payload = fetch_json_cached(
        "imf",
        url,
        {"codes": imf_codes, "indicator": indicator},
        ttl_hours=48,
        timeout=12,
        db_path=db_path,
    )
    values_root = (payload or {}).get("values", {}).get(indicator, {}) if isinstance(payload, dict) else {}
    if not isinstance(values_root, dict):
        return {"facts": [], "series": [], "source_url": url, "dataset_name": "IMF WEO DataMapper"}

    meta = IMF_INDICATORS[indicator]
    facts: List[Dict[str, Any]] = []
    series: List[Dict[str, Any]] = []

    for c_iso in iso_list:
        imf_key = _to_imf_iso(c_iso)
        yr_map = values_root.get(imf_key)
        if not isinstance(yr_map, dict):
            continue
        pts: List[Dict[str, Any]] = []
        for yr_str, raw_v in sorted(yr_map.items()):
            if not str(yr_str).isdigit():
                continue
            yr_int = int(yr_str)
            if start_year <= yr_int <= end_year and raw_v is not None:
                try:
                    pts.append({"x": str(yr_int), "y": round(float(raw_v), 2)})
                except (TypeError, ValueError):
                    continue
        if not pts:
            continue
        # Prefer latest realized/current year (<= 2026) for fact sheet
        realized = [p for p in pts if int(p["x"]) <= 2026] or pts
        latest = realized[-1]
        c_name = str(_cfg.COUNTRY_REGISTRY.get(c_iso, {}).get("name", c_iso))
        facts.append({
            "metric_name": f"{c_name} {meta['name']}",
            "metric_value": format_pct(latest["y"]),
            "raw_value": latest["y"],
            "unit": meta["unit"],
            "period": latest["x"],
            "country_iso3": c_iso,
            "dataset_name": "IMF WEO DataMapper",
            "source_url": f"https://www.imf.org/external/datamapper/{indicator}@WEO/{imf_key}",
        })
        series.append({
            "name": c_name,
            "iso3": c_iso,
            "points": pts,
        })

    return {
        "facts": facts,
        "series": series,
        "unit": meta["unit"],
        "indicator_name": meta["name"],
        "dataset_name": "IMF WEO DataMapper",
        "source_url": f"https://www.imf.org/external/datamapper/{indicator}@WEO",
    }
