"""
Commodities & FX Connectors (Zero API Key):
1. Frankfurter (ECB Reference Rates) — 5-year FX time series (USD/INR, EUR, CNY, JPY, etc.)
2. World Bank Commodity Markets "Pink Sheet" Monthly — Brent/WTI oil, EU/US/Japan LNG, gold, copper, wheat
"""

import io
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

import openpyxl
import requests

import config as _cfg
from connectors import cache_get, cache_set, fetch_json_cached, make_cache_key
from db import safe_http_request

PINK_SHEET_URL = (
    "https://thedocs.worldbank.org/en/doc/"
    "5d903e848db1d1b83e0ec8f744e55570-0350012021/related/CMO-Historical-Data-Monthly.xlsx"
)

COMMODITY_SERIES_MAP: Dict[str, Dict[str, str]] = {
    "CRUDE_BRENT": {"name": "Brent Crude Oil", "unit": "USD/bbl"},
    "CRUDE_WTI": {"name": "WTI Crude Oil", "unit": "USD/bbl"},
    "NGAS_EUR": {"name": "European Natural Gas (TTF/EU)", "unit": "USD/mmbtu"},
    "NGAS_JP": {"name": "Japan LNG Import Price", "unit": "USD/mmbtu"},
    "GOLD": {"name": "Gold", "unit": "USD/troy oz"},
    "COPPER": {"name": "Copper", "unit": "USD/mt"},
    "WHEAT_US_HRW": {"name": "Wheat (US HRW)", "unit": "USD/mt"},
}

_ECB_SUPPORTED_FX = {"INR", "EUR", "CNY", "JPY", "GBP", "KRW", "AUD", "CAD", "MXN", "BRL", "TRY", "ZAR", "SGD", "IDR", "NOK", "ILS"}


def fetch_fx_series(
    currencies: Sequence[str],
    *,
    years: int = 5,
    base: str = "USD",
    db_path: str = "",
) -> Dict[str, Any]:
    """Fetches multi-year ECB FX series via Frankfurter API and downsamples to monthly points."""
    targets = [c.upper() for c in currencies if c and c.upper() != base and c.upper() in _ECB_SUPPORTED_FX][:3]
    if not targets:
        return {"facts": [], "series": [], "source_url": "", "dataset_name": "ECB / Frankfurter FX"}

    end_dt = datetime.now(timezone.utc).date()
    start_dt = end_dt - timedelta(days=years * 365)
    to_csv = ",".join(targets)
    url = f"https://api.frankfurter.app/{start_dt.isoformat()}..{end_dt.isoformat()}?from={base}&to={to_csv}"

    payload = fetch_json_cached(
        "frankfurter_fx",
        url,
        {"base": base, "to": to_csv, "years": years},
        ttl_hours=12,
        timeout=10,
        db_path=db_path,
    )
    rates = (payload or {}).get("rates", {}) if isinstance(payload, dict) else {}
    if not isinstance(rates, dict) or not rates:
        return {"facts": [], "series": [], "source_url": url, "dataset_name": "ECB / Frankfurter FX"}

    # Downsample daily rates to 1 point per YYYY-MM (last observation of each month) for slim charts
    monthly_by_cur: Dict[str, Dict[str, float]] = {cur: {} for cur in targets}
    latest_date_by_cur: Dict[str, str] = {}
    latest_val_by_cur: Dict[str, float] = {}

    for day_str in sorted(rates.keys()):
        day_map = rates[day_str]
        if not isinstance(day_map, dict):
            continue
        ym = str(day_str)[:7]
        for cur in targets:
            if cur in day_map and day_map[cur] is not None:
                try:
                    fv = float(day_map[cur])
                    monthly_by_cur[cur][ym] = round(fv, 4)
                    latest_date_by_cur[cur] = str(day_str)
                    latest_val_by_cur[cur] = round(fv, 4)
                except (TypeError, ValueError):
                    continue

    facts: List[Dict[str, Any]] = []
    series: List[Dict[str, Any]] = []

    for cur in targets:
        ym_map = monthly_by_cur.get(cur) or {}
        if not ym_map:
            continue
        pts = [{"x": ym, "y": ym_map[ym]} for ym in sorted(ym_map.keys())]
        lv = latest_val_by_cur[cur]
        ld = latest_date_by_cur[cur]
        facts.append({
            "metric_name": f"{base}/{cur} Exchange Rate",
            "metric_value": f"{lv:.2f} {cur}",
            "raw_value": lv,
            "unit": cur,
            "period": ld,
            "country_iso3": "",
            "dataset_name": "ECB / Frankfurter FX",
            "source_url": f"https://www.frankfurter.app/",
        })
        series.append({
            "name": f"{base}/{cur}",
            "points": pts,
        })

    # If plotting multiple currencies with wildly different scales (e.g. EUR 0.93 vs INR 92.38),
    # index every series to Base = 100 at start date so all lines compare cleanly on one Y-axis.
    indexed = len(series) > 1
    if indexed:
        indexed_series: List[Dict[str, Any]] = []
        for s in series:
            pts = s.get("points") or []
            if not pts or not pts[0].get("y"):
                continue
            y0 = float(pts[0]["y"])
            if y0 <= 0:
                continue
            indexed_series.append({
                "name": s["name"],
                "points": [{"x": p["x"], "y": round((float(p["y"]) / y0) * 100.0, 2)} for p in pts],
            })
        if indexed_series:
            series = indexed_series

    return {
        "facts": facts,
        "series": series,
        "unit": "Index (Start = 100)" if indexed else f"per 1 {base}",
        "title": (
            f"Currency Move vs {base} — Indexed ({', '.join(targets)})"
            if indexed
            else f"FX Trend ({base} vs {', '.join(targets)})"
        ),
        "dataset_name": "ECB / Frankfurter FX",
        "source_url": "https://www.frankfurter.app/",
    }


def parse_pink_sheet_xlsx(
    xlsx_bytes: bytes,
    codes: Sequence[str],
    *,
    months: int = 60,
) -> Dict[str, List[Dict[str, Any]]]:
    """
    Parses World Bank CMO Historical Monthly XLSX bytes into {code: [{x: 'YYYY-MM', y: float}]}.
    """
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), read_only=True, data_only=True)
    sheet_name = "Monthly Prices" if "Monthly Prices" in wb.sheetnames else wb.sheetnames[0]
    ws = wb[sheet_name]

    wanted = set(codes)
    col_map: Dict[str, int] = {}
    out: Dict[str, List[Dict[str, Any]]] = {c: [] for c in codes}

    try:
        for row in ws.iter_rows(values_only=True):
            if not row:
                continue
            first = str(row[0] or "").strip()
            # Header row containing series codes like CRUDE_BRENT, NGAS_EUR
            if not col_map:
                found_here = {}
                for idx, cell in enumerate(row):
                    cs = str(cell or "").strip().upper()
                    if cs in wanted:
                        found_here[cs] = idx
                if found_here:
                    col_map = found_here
                continue

            # Data rows have YYYYMM or YYYYM01 format (e.g., '2024M01')
            m = re.match(r"^(\d{4})M(\d{2})$", first)
            if not m:
                continue
            ym = f"{m.group(1)}-{m.group(2)}"
            for code, col_idx in col_map.items():
                if col_idx < len(row) and row[col_idx] is not None:
                    try:
                        val = float(row[col_idx])
                        out[code].append({"x": ym, "y": round(val, 2)})
                    except (TypeError, ValueError):
                        continue
    finally:
        wb.close()

    return {k: v[-months:] for k, v in out.items() if v}


def fetch_commodity_prices(
    codes: Sequence[str] = ("CRUDE_BRENT", "NGAS_EUR"),
    *,
    months: int = 60,
    db_path: str = "",
) -> Dict[str, Any]:
    """
    Fetches official monthly commodity series from World Bank Pink Sheet (cached 7 days in api_cache).
    """
    valid_codes = [c.upper() for c in codes if c.upper() in COMMODITY_SERIES_MAP]
    if not valid_codes:
        return {"facts": [], "series": [], "source_url": PINK_SHEET_URL, "dataset_name": "World Bank Commodity Markets"}

    cache_key = make_cache_key("wb_pink_sheet", {"codes": sorted(valid_codes), "months": months})
    cached = cache_get(cache_key, db_path=db_path)
    parsed_series: Optional[Dict[str, List[Dict[str, Any]]]] = None
    if cached is not None and isinstance(cached[0], dict):
        parsed_series = cached[0]
    else:
        try:
            resp = safe_http_request(
                requests.get,
                PINK_SHEET_URL,
                max_redirects=3,
                max_bytes=12 * 1024 * 1024,
                headers={"User-Agent": _cfg.USER_AGENT},
                timeout=15,
            )
            if resp.status_code == 200 and resp.content:
                parsed_series = parse_pink_sheet_xlsx(resp.content, valid_codes, months=months)
                if parsed_series:
                    cache_set(cache_key, "wb_pink_sheet", parsed_series, PINK_SHEET_URL, ttl_hours=168, db_path=db_path)
        except Exception:
            parsed_series = None

    if not parsed_series:
        return {"facts": [], "series": [], "source_url": PINK_SHEET_URL, "dataset_name": "World Bank Commodity Markets"}

    facts: List[Dict[str, Any]] = []
    series: List[Dict[str, Any]] = []

    for code in valid_codes:
        pts = parsed_series.get(code) or []
        if not pts:
            continue
        meta = COMMODITY_SERIES_MAP[code]
        latest = pts[-1]
        facts.append({
            "metric_name": f"{meta['name']} Spot Price",
            "metric_value": f"${latest['y']:.2f} ({meta['unit']})",
            "raw_value": latest["y"],
            "unit": meta["unit"],
            "period": latest["x"],
            "country_iso3": "",
            "dataset_name": "World Bank Commodity Markets",
            "source_url": "https://www.worldbank.org/en/research/commodity-markets",
        })
        series.append({
            "name": f"{meta['name']} ({meta['unit']})",
            "code": code,
            "points": pts,
        })

    return {
        "facts": facts,
        "series": series,
        "unit": COMMODITY_SERIES_MAP[valid_codes[0]]["unit"],
        "title": "Global Commodity Price Trend (5-Year Monthly)",
        "dataset_name": "World Bank Commodity Markets",
        "source_url": "https://www.worldbank.org/en/research/commodity-markets",
    }
