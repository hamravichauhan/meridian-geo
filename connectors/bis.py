"""
BIS (Bank for International Settlements) Central Bank Policy Rates Connector (Zero API Key).
Fetches official monthly policy interest rates for major central banks (Fed, RBI, ECB, PBOC, BoJ, BoE, etc.).
"""

import csv
import io
from typing import Any, Dict, List, Sequence

import requests

import config as _cfg
from connectors import cache_get, cache_set, format_pct, make_cache_key
from db import safe_http_request

_ISO3_TO_BIS: Dict[str, str] = {
    "USA": "US",
    "IND": "IN",
    "EUR": "XM",
    "CHN": "CN",
    "JPN": "JP",
    "GBR": "GB",
    "RUS": "RU",
    "BRA": "BR",
    "TUR": "TR",
    "KOR": "KR",
    "AUS": "AU",
    "CAN": "CA",
    "MEX": "MX",
    "IDN": "ID",
    "ZAF": "ZA",
    "NOR": "NO",
    "ISR": "IL",
}
_BIS_TO_ISO3 = {v: k for k, v in _ISO3_TO_BIS.items()}


def parse_bis_policy_csv(csv_text: str, *, months: int = 60) -> Dict[str, List[Dict[str, Any]]]:
    """Parses BIS WS_CBPOL SDMX CSV into {iso3: [{x: 'YYYY-MM', y: float}]}."""
    by_iso: Dict[str, Dict[str, float]] = {}
    reader = csv.DictReader(io.StringIO(csv_text))
    for row in reader:
        ref = str(row.get("REF_AREA") or "").strip().upper()
        iso3 = _BIS_TO_ISO3.get(ref)
        if not iso3:
            continue
        period = str(row.get("TIME_PERIOD") or "").strip()
        val_raw = row.get("OBS_VALUE")
        if not period or val_raw in (None, ""):
            continue
        try:
            fv = float(val_raw)
        except (TypeError, ValueError):
            continue
        by_iso.setdefault(iso3, {})[period] = round(fv, 3)

    out: Dict[str, List[Dict[str, Any]]] = {}
    for iso3, pmap in by_iso.items():
        pts = [{"x": p, "y": pmap[p]} for p in sorted(pmap.keys())]
        if pts:
            out[iso3] = pts[-months:]
    return out


def fetch_bis_policy_rates(
    countries: Sequence[str],
    *,
    start_period: str = "2021-01",
    months: int = 60,
    db_path: str = "",
) -> Dict[str, Any]:
    """Fetches official central bank policy rates from BIS SDMX API (cached 48h)."""
    bis_codes = []
    iso_order = []
    for c in countries:
        cu = str(c or "").upper()
        if cu in _ISO3_TO_BIS and cu not in iso_order:
            iso_order.append(cu)
            bis_codes.append(_ISO3_TO_BIS[cu])
    iso_order = iso_order[:4]
    bis_codes = bis_codes[:4]
    if not bis_codes:
        return {"facts": [], "series": [], "dataset_name": "BIS Central Bank Policy Rates", "source_url": ""}

    code_expr = "+".join(bis_codes)
    url = (
        f"https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/"
        f"M.{code_expr}?startPeriod={start_period}&format=csv"
    )
    ckey = make_cache_key("bis_cbpol", {"codes": sorted(bis_codes), "start": start_period})
    cached = cache_get(ckey, db_path=db_path)
    parsed: Dict[str, List[Dict[str, Any]]] = {}
    if cached is not None and isinstance(cached[0], dict):
        parsed = cached[0]
    else:
        try:
            resp = safe_http_request(
                requests.get,
                url,
                max_redirects=3,
                max_bytes=4 * 1024 * 1024,
                headers={"User-Agent": _cfg.USER_AGENT},
                timeout=10,
            )
            if resp.status_code == 200 and resp.content:
                parsed = parse_bis_policy_csv(resp.content.decode("utf-8", errors="replace"), months=months)
                if parsed:
                    cache_set(ckey, "bis_cbpol", parsed, url, ttl_hours=48, db_path=db_path)
        except Exception:
            parsed = {}

    facts: List[Dict[str, Any]] = []
    series: List[Dict[str, Any]] = []
    for iso3 in iso_order:
        pts = parsed.get(iso3) or []
        if not pts:
            continue
        latest = pts[-1]
        c_name = str(_cfg.COUNTRY_REGISTRY.get(iso3, {}).get("name", iso3))
        facts.append({
            "metric_name": f"{c_name} Central Bank Policy Rate",
            "metric_value": format_pct(latest["y"]),
            "raw_value": latest["y"],
            "unit": "%",
            "period": latest["x"],
            "country_iso3": iso3,
            "dataset_name": "BIS Policy Rates",
            "source_url": "https://data.bis.org/topics/CBPOL",
        })
        series.append({"name": c_name, "iso3": iso3, "points": pts})

    return {
        "facts": facts,
        "series": series,
        "unit": "%",
        "title": "Central Bank Policy Interest Rates (5-Year Monthly)",
        "dataset_name": "BIS Policy Rates",
        "source_url": "https://data.bis.org/topics/CBPOL",
    }
