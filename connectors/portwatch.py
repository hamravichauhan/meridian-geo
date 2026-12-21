"""
Meridian — IMF PortWatch Maritime Chokepoints Connector (Zero-Key Public ArcGIS REST).

Fetches live daily ship transit counts (total vessels, tankers, containers) and
cargo capacity across strategic maritime chokepoints (Strait of Hormuz, Suez Canal,
Bab el-Mandeb / Red Sea, Strait of Malacca, Panama Canal, Bosporus, Taiwan Strait).
Uses tight year-filtered queries + 24-hour SQLite cache to stay well under ArcGIS quotas.
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse

import requests

import config as _cfg
from connectors import cache_get, cache_set
from db import safe_http_request

PORTWATCH_QUERY_URL = (
    "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
    "Daily_Chokepoints_Data/FeatureServer/0/query"
)
PORTWATCH_PUBLIC_URL = "https://portwatch.imf.org/pages/chokepoints"

# Verified IMF PortWatch portid mappings
CHOKEPOINT_MAP: Dict[str, Dict[str, str]] = {
    "suez": {"portid": "chokepoint1", "name": "Suez Canal"},
    "panama": {"portid": "chokepoint2", "name": "Panama Canal"},
    "bosporus": {"portid": "chokepoint3", "name": "Bosporus Strait"},
    "bab_el_mandeb": {"portid": "chokepoint4", "name": "Bab el-Mandeb (Red Sea)"},
    "malacca": {"portid": "chokepoint5", "name": "Strait of Malacca"},
    "hormuz": {"portid": "chokepoint6", "name": "Strait of Hormuz"},
    "cape_of_good_hope": {"portid": "chokepoint7", "name": "Cape of Good Hope"},
    "gibraltar": {"portid": "chokepoint8", "name": "Strait of Gibraltar"},
    "taiwan": {"portid": "chokepoint11", "name": "Taiwan Strait"},
}


def _fmt_epoch_ms_date(raw_val: Any) -> str:
    if isinstance(raw_val, str) and len(raw_val) >= 10:
        return raw_val[:10]
    try:
        ms = int(raw_val)
        dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""


def fetch_chokepoint_transits(
    chokepoint_key: str,
    *,
    days: int = 60,
    db_path: str = "",
    timeout: int = 9,
) -> Dict[str, Any]:
    """
    Fetches daily vessel transit counts (Total, Tanker, Container) for a maritime chokepoint
    from IMF PortWatch. Returns facts + chart series ready for ECharts.
    """
    meta = CHOKEPOINT_MAP.get(str(chokepoint_key or "").strip().lower())
    if not meta:
        return {
            "chokepoint": chokepoint_key,
            "dataset_name": "IMF PortWatch Chokepoints",
            "source_url": PORTWATCH_PUBLIC_URL,
            "facts": [],
            "series": [],
        }

    portid = meta["portid"]
    port_name = meta["name"]
    cur_year = datetime.now(timezone.utc).year
    cache_key = f"imf_portwatch:{portid}:{cur_year}:{days}"
    cached = cache_get(cache_key, db_path=db_path)

    rows: List[Dict[str, Any]] = []
    if cached and isinstance(cached[0], dict) and isinstance(cached[0].get("rows"), list):
        rows = cached[0]["rows"]
    else:
        where_clause = f"portid='{portid}' AND year >= {cur_year - 1}"
        params = {
            "where": where_clause,
            "outFields": "date,year,month,day,portid,portname,n_total,n_tanker,n_container,capacity",
            "orderByFields": "date DESC",
            "resultRecordCount": str(max(14, min(int(days), 120))),
            "f": "json",
        }
        full_url = f"{PORTWATCH_QUERY_URL}?{urllib.parse.urlencode(params)}"
        try:
            resp = safe_http_request(
                requests.get,
                full_url,
                max_redirects=2,
                max_bytes=2 * 1024 * 1024,
                headers={"User-Agent": _cfg.USER_AGENT, "Accept": "application/json"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and not payload.get("error"):
                    feats = payload.get("features") or []
                    for ft in feats:
                        attrs = (ft or {}).get("attributes") or {}
                        dt_str = _fmt_epoch_ms_date(attrs.get("date"))
                        if not dt_str and attrs.get("year") and attrs.get("month") and attrs.get("day"):
                            dt_str = f"{int(attrs['year']):04d}-{int(attrs['month']):02d}-{int(attrs['day']):02d}"
                        if not dt_str:
                            continue
                        rows.append({
                            "date": dt_str,
                            "portname": str(attrs.get("portname") or port_name),
                            "n_total": int(attrs.get("n_total") or 0),
                            "n_tanker": int(attrs.get("n_tanker") or 0),
                            "n_container": int(attrs.get("n_container") or 0),
                            "capacity": int(attrs.get("capacity") or 0),
                        })
                    if rows:
                        rows.sort(key=lambda r: r["date"])
                        cache_set(
                            cache_key,
                            "imf_portwatch",
                            {"rows": rows},
                            PORTWATCH_PUBLIC_URL,
                            ttl_hours=24,
                            db_path=db_path,
                        )
        except Exception:
            rows = []

    if not rows:
        return {
            "chokepoint": port_name,
            "dataset_name": "IMF PortWatch Chokepoints",
            "source_url": PORTWATCH_PUBLIC_URL,
            "facts": [],
            "series": [],
        }

    # Build clean chart series + auditable 7-day average vs prior 30-day average facts
    total_pts = [{"x": r["date"], "y": r["n_total"]} for r in rows]
    tanker_pts = [{"x": r["date"], "y": r["n_tanker"]} for r in rows]
    container_pts = [{"x": r["date"], "y": r["n_container"]} for r in rows]

    latest = rows[-1]
    recent_7 = rows[-7:] if len(rows) >= 7 else rows
    avg7_total = round(sum(r["n_total"] for r in recent_7) / len(recent_7), 1)
    avg7_tanker = round(sum(r["n_tanker"] for r in recent_7) / len(recent_7), 1)

    prior_slice = rows[-37:-7] if len(rows) >= 14 else []
    delta_str = ""
    if prior_slice:
        prior_avg = sum(r["n_total"] for r in prior_slice) / len(prior_slice)
        if prior_avg > 0:
            pct = round(((avg7_total - prior_avg) / prior_avg) * 100.0, 1)
            sign = "+" if pct >= 0 else ""
            delta_str = f" ({sign}{pct}% vs prior 30d avg)"

    facts = [
        {
            "metric_name": f"{port_name} Daily Vessel Transits (7d avg)",
            "metric_value": f"{avg7_total} ships/day{delta_str}",
            "raw_value": avg7_total,
            "unit": "ships/day",
            "period": latest["date"],
            "country_iso3": "",
            "dataset_name": "IMF PortWatch Chokepoints",
            "source_url": PORTWATCH_PUBLIC_URL,
        },
        {
            "metric_name": f"{port_name} Daily Tanker Transits (7d avg)",
            "metric_value": f"{avg7_tanker} tankers/day",
            "raw_value": avg7_tanker,
            "unit": "tankers/day",
            "period": latest["date"],
            "country_iso3": "",
            "dataset_name": "IMF PortWatch Chokepoints",
            "source_url": PORTWATCH_PUBLIC_URL,
        },
    ]

    series = [
        {"name": "All Vessels", "points": total_pts},
        {"name": "Tankers", "points": tanker_pts},
        {"name": "Container Ships", "points": container_pts},
    ]

    return {
        "chokepoint": port_name,
        "dataset_name": "IMF PortWatch Chokepoints",
        "source_url": PORTWATCH_PUBLIC_URL,
        "facts": facts,
        "series": series,
    }
