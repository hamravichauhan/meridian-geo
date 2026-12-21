"""
World Bank API v2 Connector (Zero API Key).
Fetches official WDI macro, trade, energy, and military expenditure indicators.
"""

from typing import Any, Dict, List, Sequence

import config as _cfg
from connectors import fetch_json_cached, format_pct, format_usd

WB_INDICATORS: Dict[str, Dict[str, str]] = {
    "NY.GDP.MKTP.CD": {"name": "GDP (Current USD)", "unit": "USD", "fmt": "usd"},
    "NE.TRD.GNFS.ZS": {"name": "Trade (% of GDP)", "unit": "%", "fmt": "pct"},
    "FP.CPI.TOTL.ZG": {"name": "CPI Inflation (Annual %)", "unit": "%", "fmt": "pct"},
    "MS.MIL.XPND.GD.ZS": {"name": "Military Expenditure (% of GDP)", "unit": "%", "fmt": "pct"},
    "EG.IMP.CONS.ZS": {"name": "Net Energy Imports (% of Energy Use)", "unit": "%", "fmt": "pct"},
}

# World Bank uses EUU for European Union instead of EUR
_WB_ISO_MAP = {"EUR": "EUU"}


def _to_wb_iso(iso3: str) -> str:
    return _WB_ISO_MAP.get(iso3.upper(), iso3.upper())


def fetch_worldbank_indicator(
    countries: Sequence[str],
    indicator: str,
    *,
    years: int = 6,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Fetches a World Bank v2 indicator for up to 4 ISO3 countries.
    Returns {"facts": [...], "series": [...], "source_url": str, "dataset_name": str}.
    """
    iso_list = [c.upper() for c in countries if c][:4]
    if not iso_list or indicator not in WB_INDICATORS:
        return {"facts": [], "series": [], "source_url": "", "dataset_name": "World Bank WDI"}

    wb_codes = ";".join(_to_wb_iso(c) for c in iso_list)
    url = (
        f"https://api.worldbank.org/v2/country/{wb_codes}/indicator/{indicator}"
        f"?format=json&per_page={max(20, len(iso_list) * (years + 4))}"
    )
    payload = fetch_json_cached(
        "worldbank",
        url,
        {"codes": wb_codes, "indicator": indicator},
        ttl_hours=48,
        timeout=14,
        db_path=db_path,
    )
    if not isinstance(payload, list) or len(payload) < 2 or not isinstance(payload[1], list):
        return {"facts": [], "series": [], "source_url": url, "dataset_name": "World Bank WDI"}

    meta = WB_INDICATORS[indicator]
    by_country: Dict[str, List[Dict[str, Any]]] = {}
    for row in payload[1]:
        if not isinstance(row, dict) or row.get("value") is None:
            continue
        c_iso = str(row.get("countryiso3code") or "").upper()
        if c_iso == "EUU":
            c_iso = "EUR"
        yr = str(row.get("date") or "").strip()
        if not c_iso or not yr.isdigit():
            continue
        try:
            val = float(row["value"])
        except (TypeError, ValueError):
            continue
        by_country.setdefault(c_iso, []).append({"x": yr, "y": round(val, 3)})

    facts: List[Dict[str, Any]] = []
    series: List[Dict[str, Any]] = []

    for c_iso in iso_list:
        pts = sorted(by_country.get(c_iso, []), key=lambda p: p["x"])
        if not pts:
            continue
        recent = pts[-years:]
        latest = recent[-1]
        c_name = str(_cfg.COUNTRY_REGISTRY.get(c_iso, {}).get("name", c_iso))
        display_val = (
            format_usd(latest["y"]) if meta["fmt"] == "usd" else format_pct(latest["y"])
        )
        facts.append({
            "metric_name": f"{c_name} {meta['name']}",
            "metric_value": display_val,
            "raw_value": latest["y"],
            "unit": meta["unit"],
            "period": latest["x"],
            "country_iso3": c_iso,
            "dataset_name": "World Bank WDI",
            "source_url": f"https://data.worldbank.org/indicator/{indicator}?locations={_to_wb_iso(c_iso)}",
        })
        series.append({
            "name": c_name,
            "iso3": c_iso,
            "points": recent,
        })

    return {
        "facts": facts,
        "series": series,
        "unit": meta["unit"],
        "indicator_name": meta["name"],
        "dataset_name": "World Bank WDI",
        "source_url": f"https://data.worldbank.org/indicator/{indicator}",
    }
