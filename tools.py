"""
Meridian — Flagship Geopolitical Tools:
  1. Side-by-Side Country Comparison Workbench (`/compare?a=IND&b=USA`)
  2. Global Flashpoint & Maritime Chokepoint Map Data (`/map`)
  3. 60-Second Daily World Brief Digest (`/daily`, `/daily.xml`)
  4. Optional Free Telegram Channel Auto-Broadcaster
  5. Editorial 1200x630 SVG OpenGraph Share Cards (`/og/{slug}.svg`)
"""

import html as _html
import json
import os
import textwrap
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import requests

import config as _cfg
import db
import deep_analysis
import facts as _facts
import visuals
from connectors.bis import fetch_bis_policy_rates
from connectors.commodities import fetch_fx_series
from connectors.comtrade import fetch_bilateral_trade
from connectors.imf import fetch_imf_indicator
from connectors.portwatch import CHOKEPOINT_MAP, fetch_chokepoint_transits
from connectors.worldbank import fetch_worldbank_indicator

# Verified (lat, lon) coordinates for all countries in COUNTRY_REGISTRY
COUNTRY_COORDS: Dict[str, Tuple[float, float]] = {
    "IND": (21.0, 78.9),
    "USA": (39.8, -98.5),
    "CHN": (35.8, 104.2),
    "EUR": (50.8, 10.4),
    "RUS": (61.5, 95.0),
    "JPN": (36.2, 138.2),
    "KOR": (35.9, 127.8),
    "TWN": (23.7, 121.0),
    "AUS": (-25.3, 133.8),
    "GBR": (54.5, -2.5),
    "DEU": (51.2, 10.4),
    "FRA": (46.2, 2.2),
    "SAU": (23.9, 45.1),
    "IRN": (32.4, 53.7),
    "ISR": (31.0, 34.8),
    "ARE": (23.4, 53.8),
    "QAT": (25.3, 51.2),
    "UKR": (48.4, 31.2),
    "BRA": (-14.2, -51.9),
    "CAN": (56.1, -106.3),
    "MEX": (23.6, -102.5),
    "VNM": (14.1, 108.3),
    "IDN": (-2.5, 118.0),
    "SGP": (1.35, 103.8),
    "PAK": (30.4, 69.3),
    "BGD": (23.7, 90.4),
    "TUR": (39.0, 35.2),
    "ZAF": (-30.6, 22.9),
    "EGY": (26.8, 30.8),
    "NOR": (60.5, 8.5),
}

# Strategic Maritime Chokepoints (lat, lon, portwatch key, description)
STRATEGIC_CHOKEPOINTS: List[Dict[str, Any]] = [
    {"key": "hormuz", "name": "Strait of Hormuz", "lat": 26.56, "lon": 56.25, "share": "~20% of global oil & LNG"},
    {"key": "bab_el_mandeb", "name": "Bab el-Mandeb (Red Sea)", "lat": 12.58, "lon": 43.33, "share": "Europe–Asia container & crude artery"},
    {"key": "suez", "name": "Suez Canal", "lat": 30.58, "lon": 32.30, "share": "~12% of global seaborne trade"},
    {"key": "malacca", "name": "Strait of Malacca", "lat": 2.50, "lon": 101.20, "share": "Primary Indo-Pacific energy & goods corridor"},
    {"key": "panama", "name": "Panama Canal", "lat": 9.08, "lon": -79.68, "share": "Americas–Asia LNG & container link"},
    {"key": "bosporus", "name": "Bosporus Strait", "lat": 41.12, "lon": 29.07, "share": "Black Sea grain & crude export gateway"},
    {"key": "taiwan", "name": "Taiwan Strait", "lat": 24.50, "lon": 119.80, "share": "Semiconductor & East Asian freight corridor"},
]


def _project_svg_xy(lat: float, lon: float, width: float = 1000.0, height: float = 500.0) -> Tuple[float, float]:
    """Equirectangular projection mapping (lat, lon) onto clean SVG canvas coordinates."""
    x = round(((lon + 180.0) / 360.0) * width, 1)
    y = round(((90.0 - lat) / 180.0) * height, 1)
    return x, y


# ---------------------------------------------------------------------------
# 1. Side-by-Side Country Comparison Workbench (`/compare`)
# ---------------------------------------------------------------------------
def build_country_comparison(
    iso_a: str,
    iso_b: str,
    *,
    db_path: str = "",
    fetch_live: bool = True,
) -> Dict[str, Any]:
    """
    Compares any 2 registered countries side-by-side across official bilateral trade,
    macro indicators, defense spend, energy imports, central bank policy rates, and
    shared active Meridian dossiers.
    """
    a = str(iso_a or "IND").upper()
    b = str(iso_b or "USA").upper()
    if a not in _cfg.COUNTRY_REGISTRY:
        a = "IND"
    if b not in _cfg.COUNTRY_REGISTRY or b == a:
        b = "USA" if a != "USA" else "CHN"

    meta_a = _cfg.COUNTRY_REGISTRY[a]
    meta_b = _cfg.COUNTRY_REGISTRY[b]
    name_a = str(meta_a["name"])
    name_b = str(meta_b["name"])

    res_trade: Dict[str, Any] = {"facts": [], "series": []}
    res_gdp: Dict[str, Any] = {"facts": [], "series": []}
    res_inf: Dict[str, Any] = {"facts": [], "series": []}
    res_debt: Dict[str, Any] = {"facts": [], "series": []}
    res_mil: Dict[str, Any] = {"facts": [], "series": []}
    res_en: Dict[str, Any] = {"facts": [], "series": []}
    res_bis: Dict[str, Any] = {"facts": [], "series": []}
    res_fx: Dict[str, Any] = {"facts": [], "series": []}

    fx_curs = []
    for c_iso in (a, b):
        cur = str(_cfg.COUNTRY_REGISTRY.get(c_iso, {}).get("currency", ""))
        if cur and cur != "USD" and cur not in fx_curs:
            fx_curs.append(cur)

    if fetch_live:
        with ThreadPoolExecutor(max_workers=6) as pool:
            f_trade = pool.submit(fetch_bilateral_trade, a, b, db_path=db_path)
            f_gdp = pool.submit(fetch_imf_indicator, [a, b], "NGDP_RPCH", db_path=db_path)
            f_inf = pool.submit(fetch_imf_indicator, [a, b], "PCPIPCH", db_path=db_path)
            f_debt = pool.submit(fetch_imf_indicator, [a, b], "GGXWDG_NGDP", db_path=db_path)
            f_mil = pool.submit(fetch_worldbank_indicator, [a, b], "MS.MIL.XPND.GD.ZS", db_path=db_path)
            f_en = pool.submit(fetch_worldbank_indicator, [a, b], "EG.IMP.CONS.ZS", db_path=db_path)
            f_bis = pool.submit(fetch_bis_policy_rates, [a, b], db_path=db_path)
            f_fx = pool.submit(fetch_fx_series, fx_curs, years=5, base="USD", db_path=db_path) if fx_curs else None
            jobs = [
                ("trade", f_trade), ("gdp", f_gdp), ("inf", f_inf),
                ("debt", f_debt), ("mil", f_mil), ("en", f_en), ("bis", f_bis),
            ]
            if f_fx is not None:
                jobs.append(("fx", f_fx))
            for name_ref, fut in jobs:
                try:
                    val = fut.result(timeout=16)
                    if name_ref == "trade":
                        res_trade = val
                    elif name_ref == "gdp":
                        res_gdp = val
                    elif name_ref == "inf":
                        res_inf = val
                    elif name_ref == "debt":
                        res_debt = val
                    elif name_ref == "mil":
                        res_mil = val
                    elif name_ref == "en":
                        res_en = val
                    elif name_ref == "bis":
                        res_bis = val
                    elif name_ref == "fx":
                        res_fx = val
                except Exception:
                    pass

    def _pair_row(label: str, fact_list: Sequence[Dict[str, Any]], dataset: str, default_url: str, lower_better: bool = False) -> Optional[Dict[str, str]]:
        fa = next((f for f in fact_list if str(f.get("country_iso3", "")).upper() == a), None)
        fb = next((f for f in fact_list if str(f.get("country_iso3", "")).upper() == b), None)
        if not fa and not fb:
            return None
        spread = "—"
        try:
            if fa and fb and fa.get("raw_value") is not None and fb.get("raw_value") is not None:
                va = float(fa["raw_value"])
                vb = float(fb["raw_value"])
                diff = va - vb
                if abs(diff) < 0.05:
                    spread = "Roughly even"
                else:
                    leader = name_a if diff > 0 else name_b
                    spread = f"{leader} +{abs(diff):.1f} pts higher"
        except Exception:
            spread = "—"
        return {
            "metric": label,
            "val_a": str(fa["metric_value"]) if fa else "—",
            "val_b": str(fb["metric_value"]) if fb else "—",
            "spread": spread,
            "period": str((fa or fb).get("period", "")),
            "dataset": str((fa or fb).get("dataset_name", dataset)),
            "safe_url": db.sanitize_http_url((fa or fb).get("source_url", default_url)),
        }

    rows: List[Dict[str, str]] = []
    for lbl, fl, ds, url in (
        ("Real GDP Growth (Annual %)", res_gdp.get("facts", []), "IMF WEO", "https://www.imf.org/external/datamapper/"),
        ("Consumer Price Inflation (%)", res_inf.get("facts", []), "IMF WEO", "https://www.imf.org/external/datamapper/"),
        ("Central Bank Policy Rate (%)", res_bis.get("facts", []), "BIS", "https://data.bis.org/"),
        ("General Govt. Gross Debt (% GDP)", res_debt.get("facts", []), "IMF WEO", "https://www.imf.org/external/datamapper/"),
        ("Military Expenditure (% of GDP)", res_mil.get("facts", []), "World Bank WDI", "https://data.worldbank.org/"),
        ("Net Energy Imports (% of Use)", res_en.get("facts", []), "World Bank WDI", "https://data.worldbank.org/"),
    ):
        r = _pair_row(lbl, fl, ds, url)
        if r:
            rows.append(r)

    charts: List[Dict[str, Any]] = []
    for ck, title, ctype, unit, series, ds, src_url in (
        (
            "bilateral_trade",
            res_trade.get("title") or f"{name_a}–{name_b} Bilateral Merchandise Trade",
            "bar",
            res_trade.get("unit", "USD Billions"),
            res_trade.get("series") or [],
            res_trade.get("dataset_name", "World Bank WITS"),
            res_trade.get("source_url", "https://wits.worldbank.org/"),
        ),
        (
            "policy_rates",
            f"Central Bank Policy Rates: {name_a} vs. {name_b}",
            "line",
            "%",
            res_bis.get("series") or [],
            res_bis.get("dataset_name", "BIS Policy Rates"),
            res_bis.get("source_url", "https://data.bis.org/"),
        ),
        (
            "gdp_growth",
            f"Real GDP Growth (%): {name_a} vs. {name_b}",
            "line",
            "%",
            res_gdp.get("series") or [],
            res_gdp.get("dataset_name", "IMF World Economic Outlook"),
            res_gdp.get("source_url", "https://www.imf.org/external/datamapper/"),
        ),
        (
            "fx_compare",
            res_fx.get("title") or f"Currency Move vs USD ({name_a} / {name_b})",
            "line",
            res_fx.get("unit", "Index (Start = 100)"),
            res_fx.get("series") or [],
            res_fx.get("dataset_name", "ECB / Frankfurter FX"),
            res_fx.get("source_url", "https://www.frankfurter.app/"),
        ),
    ):
        if series:
            subtitle = _facts._compute_chart_insight(series, unit, ds)
            spec = {
                "title": title,
                "chart_type": ctype,
                "unit": unit,
                "event_date": "",
                "series": series,
            }
            charts.append({
                "key": ck,
                "title": title,
                "subtitle": subtitle,
                "dataset_name": ds,
                "safe_source_url": db.sanitize_http_url(src_url),
                "spec_json": json.dumps(spec),
            })

    # Query shared active Meridian dossiers involving BOTH countries
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    shared_briefs: List[Dict[str, Any]] = []
    try:
        all_rows = conn.execute(
            """
            SELECT slug, title, pillar, countries_json, event_date, impact_score, source_count
            FROM dossiers WHERE status = 'active'
            ORDER BY impact_score DESC, event_date DESC LIMIT 120
            """
        ).fetchall()
        for r in all_rows:
            try:
                cs = set(str(x).upper() for x in json.loads(str(r["countries_json"] or "[]")))
            except Exception:
                cs = set()
            if a in cs and b in cs:
                shared_briefs.append({
                    "slug": str(r["slug"]),
                    "title": str(r["title"]),
                    "pillar": str(r["pillar"]),
                    "pillar_label": str(_cfg.PILLARS.get(str(r["pillar"]), {}).get("short", str(r["pillar"]).title())),
                    "event_date": str(r["event_date"]),
                    "impact_score": int(r["impact_score"] or 0),
                    "source_count": int(r["source_count"] or 1),
                })
                if len(shared_briefs) >= 8:
                    break
    finally:
        conn.close()

    return {
        "iso_a": a,
        "iso_b": b,
        "name_a": name_a,
        "name_b": name_b,
        "trade_facts": res_trade.get("facts") or [],
        "trade_balance_label": str(res_trade.get("balance_label") or ""),
        "trade_balance_value": str(res_trade.get("balance_value") or ""),
        "trade_period": str(res_trade.get("latest_period") or ""),
        "rows": rows,
        "charts": charts[:4],
        "shared_briefs": shared_briefs,
    }


# ---------------------------------------------------------------------------
# 6. Forward-Looking Geopolitical Calendar (`/calendar`)
# ---------------------------------------------------------------------------
def build_geopolitical_calendar(*, limit: int = 30, db_path: str = "") -> List[Dict[str, Any]]:
    """
    Aggregates verified upcoming milestones, tariff deadlines, policy reviews,
    and official watch-triggers extracted across active Meridian dossiers.
    """
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT slug, title, pillar, countries_json, event_date, impact_score, impact_matrix_json
            FROM dossiers
            WHERE status = 'active'
            ORDER BY impact_score DESC, event_date DESC
            LIMIT 120
            """
        ).fetchall()
    finally:
        conn.close()

    events: List[Dict[str, Any]] = []
    seen = set()
    for r in rows:
        d = dict(r)
        try:
            im = json.loads(str(d.get("impact_matrix_json") or "{}"))
        except Exception:
            im = {}
        try:
            cs = [str(c).upper() for c in json.loads(str(d.get("countries_json") or "[]"))]
        except Exception:
            cs = []
        triggers = im.get("watch_triggers") or []
        for trig in triggers:
            if not isinstance(trig, dict):
                continue
            ev_txt = " ".join(str(trig.get("event") or "").split()).strip()
            dt_str = str(trig.get("date") or "Upcoming").strip()
            if not ev_txt:
                continue
            sig = f"{dt_str.lower()}|{ev_txt.lower()[:60]}"
            if sig in seen:
                continue
            seen.add(sig)
            is_dated = bool(dt_str[:4].isdigit() or any(m in dt_str.lower() for m in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", "q1", "q2", "q3", "q4")))
            events.append({
                "date": dt_str,
                "is_dated": is_dated,
                "event": ev_txt,
                "brief_slug": str(d["slug"]),
                "brief_title": str(d["title"]),
                "pillar": str(d["pillar"]),
                "pillar_label": str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title())),
                "countries": cs[:3],
                "impact_score": int(d.get("impact_score") or 0),
                "safe_url": db.sanitize_http_url(trig.get("url", "")),
            })
            if len(events) >= limit:
                break
        if len(events) >= limit:
            break

    # Put explicit dated milestones first, then ongoing official watchpoints by impact
    events.sort(key=lambda e: (0 if e["is_dated"] else 1, -e["impact_score"], e["date"]))
    return events


# ---------------------------------------------------------------------------
# 2. Interactive World Flashpoint & Chokepoint Map Data (`/map`)
# ---------------------------------------------------------------------------
def build_world_map_data(*, db_path: str = "") -> Dict[str, Any]:
    """
    Aggregates live active geopolitical hotspots by country + strategic maritime
    chokepoints into clean SVG coordinates for the interactive Editorial World Map.
    """
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        d_rows = conn.execute(
            """
            SELECT id, slug, title, pillar, countries_json, event_date, impact_score, source_count
            FROM dossiers WHERE status = 'active'
            ORDER BY impact_score DESC, event_date DESC LIMIT 150
            """
        ).fetchall()
    finally:
        conn.close()

    country_agg: Dict[str, Dict[str, Any]] = {}
    choke_mentions: Dict[str, List[Dict[str, Any]]] = {cp["key"]: [] for cp in STRATEGIC_CHOKEPOINTS}

    for r in d_rows:
        d = dict(r)
        imp = int(d.get("impact_score") or 0)
        try:
            cs = [str(x).upper() for x in json.loads(str(d.get("countries_json") or "[]"))]
        except Exception:
            cs = []
        for iso in cs:
            if iso not in COUNTRY_COORDS:
                continue
            entry = country_agg.setdefault(iso, {
                "iso3": iso,
                "name": str(_cfg.COUNTRY_REGISTRY.get(iso, {}).get("name", iso)),
                "brief_count": 0,
                "max_impact": 0,
                "top_slug": "",
                "top_title": "",
                "pillar": str(d["pillar"]),
            })
            entry["brief_count"] += 1
            if imp >= entry["max_impact"]:
                entry["max_impact"] = imp
                entry["top_slug"] = str(d["slug"])
                entry["top_title"] = str(d["title"])
                entry["pillar"] = str(d["pillar"])

        # Match maritime chokepoints
        for cp_key in visuals.detect_chokepoints(str(d["title"]), ""):
            if cp_key in choke_mentions and len(choke_mentions[cp_key]) < 3:
                choke_mentions[cp_key].append({
                    "slug": str(d["slug"]),
                    "title": str(d["title"]),
                    "impact_score": imp,
                    "event_date": str(d["event_date"]),
                })

    hotspots: List[Dict[str, Any]] = []
    for iso, ag in sorted(country_agg.items(), key=lambda kv: (-kv[1]["max_impact"], -kv[1]["brief_count"])):
        lat, lon = COUNTRY_COORDS[iso]
        x, y = _project_svg_xy(lat, lon)
        radius = 5 + min(11, int(ag["max_impact"] / 10))
        hotspots.append({
            **ag,
            "lat": lat,
            "lon": lon,
            "x": x,
            "y": y,
            "radius": radius,
            "severity": "high" if ag["max_impact"] >= 60 else ("medium" if ag["max_impact"] >= 35 else "low"),
        })

    chokepoints_out: List[Dict[str, Any]] = []
    for cp in STRATEGIC_CHOKEPOINTS:
        x, y = _project_svg_xy(cp["lat"], cp["lon"])
        related = choke_mentions.get(cp["key"], [])
        status = "elevated" if related else "monitoring"
        chokepoints_out.append({
            **cp,
            "x": x,
            "y": y,
            "status": status,
            "related_briefs": related,
        })

    return {
        "hotspots": hotspots,
        "chokepoints": chokepoints_out,
        "active_countries": len(hotspots),
        "elevated_chokepoints": sum(1 for c in chokepoints_out if c["status"] == "elevated"),
    }


# ---------------------------------------------------------------------------
# 3. 60-Second Daily World Brief Digest (`/daily`)
# ---------------------------------------------------------------------------
def build_daily_digest(*, limit: int = 5, db_path: str = "") -> Dict[str, Any]:
    """Compiles the Top 5 global developments into a 60-second executive morning briefing."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT d.*,
                   da.bottom_line AS deep_bottom_line,
                   (SELECT COUNT(*) FROM dossier_facts f WHERE f.dossier_id = d.id) AS fact_count,
                   (SELECT COUNT(*) FROM dossier_charts c WHERE c.dossier_id = d.id) AS chart_count,
                   (SELECT f.metric_name || ': ' || f.metric_value || ' (' || f.period || ')'
                    FROM dossier_facts f WHERE f.dossier_id = d.id ORDER BY f.id ASC LIMIT 1) AS top_metric
            FROM dossiers d
            LEFT JOIN dossier_deep_analysis da ON da.dossier_id = d.id
            WHERE d.status = 'active'
            ORDER BY d.impact_score DESC, (chart_count > 0) DESC, d.event_date DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 10)),),
        ).fetchall()
    finally:
        conn.close()

    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        try:
            bullets = json.loads(str(d.get("brief_bullets_json") or "[]"))
        except Exception:
            bullets = []
        try:
            countries = json.loads(str(d.get("countries_json") or "[]"))
        except Exception:
            countries = []
        verdict = str(d.get("deep_bottom_line") or "").strip() or (str(bullets[0]) if bullets else str(d["title"]))
        extra_bullets = [b for b in bullets[:3] if b and b.strip() != verdict.strip()][:2]
        imp = int(d.get("impact_score") or 0)
        items.append({
            "slug": str(d["slug"]),
            "title": str(d["title"]),
            "pillar": str(d["pillar"]),
            "pillar_label": str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title())),
            "countries": countries,
            "event_date": str(d["event_date"]),
            "impact_score": imp,
            "impact_tier": "High" if imp >= 60 else ("Medium" if imp >= 35 else "Low"),
            "source_count": int(d.get("source_count") or 1),
            "fact_count": int(d.get("fact_count") or 0),
            "chart_count": int(d.get("chart_count") or 0),
            "top_metric": str(d.get("top_metric") or ""),
            "verdict": verdict,
            "extra_bullets": extra_bullets,
        })

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    md_lines = [f"# Meridian 60-Second World Brief — {today_str}", ""]
    for idx, it in enumerate(items, start=1):
        md_lines.append(f"{idx}. **{it['title']}** (Impact {it['impact_score']}/100 · {it['pillar_label']})")
        md_lines.append(f"   {it['verdict']}")
        md_lines.append("")

    return {
        "date": today_str,
        "items": items,
        "share_markdown": "\n".join(md_lines).strip(),
    }


# ---------------------------------------------------------------------------
# 4. Optional Free Telegram Channel Auto-Broadcaster
# ---------------------------------------------------------------------------
def broadcast_breaking_to_telegram(
    dossier_id: int,
    *,
    base_url: str = "",
    db_path: str = "",
) -> bool:
    """
    Posts a high-impact brief (Impact >= 75) once to a configured public Telegram channel.
    No-ops cleanly unless TELEGRAM_BOT_TOKEN and TELEGRAM_CHANNEL_ID are set.
    """
    if os.getenv("MERIDIAN_TESTING", "").strip() == "1":
        return False
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    channel = os.getenv("TELEGRAM_CHANNEL_ID", "").strip()
    if not token or not channel:
        return False

    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        already = conn.execute(
            "SELECT 1 FROM dossier_updates WHERE dossier_id = ? AND event_type = 'telegram_broadcast' LIMIT 1",
            (dossier_id,),
        ).fetchone()
        if already:
            return False
        row = conn.execute("SELECT * FROM dossiers WHERE id = ? LIMIT 1", (dossier_id,)).fetchone()
        if not row or int(row["impact_score"] or 0) < 75:
            return False
        d = dict(row)
        top_fact = conn.execute(
            "SELECT metric_name, metric_value, period FROM dossier_facts WHERE dossier_id = ? ORDER BY id ASC LIMIT 1",
            (dossier_id,),
        ).fetchone()
    finally:
        conn.close()

    # Only auto-broadcast fresh stories (last 48 hours) so enabling the bot never floods old archives
    ev_date_str = str(d.get("event_date") or "")[:10]
    if ev_date_str:
        try:
            ev_dt = datetime.strptime(ev_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if (datetime.now(timezone.utc) - ev_dt).days > 2:
                return False
        except Exception:
            pass

    d["pillar_label"] = str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title()))
    metric_line = (
        f"{top_fact['metric_name']}: {top_fact['metric_value']} ({top_fact['period']})"
        if top_fact
        else ""
    )

    deep = deep_analysis.load_deep_analysis(dossier_id, db_path=db_path)
    verdict = (deep or {}).get("bottom_line") or ""
    if not verdict:
        try:
            bullets = json.loads(str(d.get("brief_bullets_json") or "[]"))
            verdict = str(bullets[0]) if bullets else ""
        except Exception:
            verdict = ""

    site = (base_url or os.getenv("MERIDIAN_PUBLIC_URL") or "https://meridian-geo.ravichauhanbhai26.workers.dev").rstrip("/")
    link = f"{site}/brief/{d['slug']}"
    caption = (
        f"<b>{_html.escape(str(d['title']))}</b>\n\n"
        f"{_html.escape(verdict[:320])}\n\n"
        f"Impact: <b>{int(d['impact_score'])}/100</b> · {d['pillar_label']}\n"
        f"Full brief, charts &amp; sources: {link}"
    )
    sent = False
    try:
        png_bytes = build_og_png_card(d, top_metric=metric_line)
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": channel, "caption": caption[:1020], "parse_mode": "HTML"},
            files={"photo": ("meridian_brief.png", png_bytes, "image/png")},
            timeout=10,
        )
        sent = resp.status_code == 200
    except Exception:
        sent = False

    if not sent:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": channel, "text": caption, "parse_mode": "HTML", "disable_web_page_preview": False},
                timeout=8,
            )
            sent = resp.status_code == 200
        except Exception:
            sent = False

    if sent:
        deep_analysis.record_dossier_update(
            dossier_id, "telegram_broadcast", "Posted to Telegram briefing channel.", db_path=db_path
        )
        return True
    return False


# ---------------------------------------------------------------------------
# 5. Dynamic Editorial OpenGraph SVG Share Card (`/og/{slug}.svg`)
# ---------------------------------------------------------------------------
def build_og_svg_card(dossier: Dict[str, Any], top_metric: str = "") -> str:
    """Renders a crisp 1200x630 editorial OpenGraph SVG card matching ExtrovertNerd dark tokens."""
    title = str(dossier.get("title") or "Meridian Intelligence Brief")
    wrapped = textwrap.wrap(title, width=38)[:3]
    if len(wrapped) == 3 and len(title) > sum(len(x) for x in wrapped) + 4:
        wrapped[2] = wrapped[2].rstrip(" .,:;") + "..."

    pillar = _html.escape(str(dossier.get("pillar_label") or dossier.get("pillar", "")).upper())
    event_date = _html.escape(str(dossier.get("event_date") or ""))
    imp = int(dossier.get("impact_score") or 0)
    src_cnt = int(dossier.get("source_count") or 1)
    metric_line = _html.escape(top_metric[:78]) if top_metric else f"Audited against {src_cnt} primary source(s) & official datasets"

    title_svg = ""
    y_pos = 235
    for line in wrapped:
        title_svg += f'<text x="72" y="{y_pos}" fill="#f3f2ed" font-family="Inter, system-ui, sans-serif" font-size="48" font-weight="700">{_html.escape(line)}</text>\n'
        y_pos += 62

    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630">
  <rect width="1200" height="630" fill="#0f0f0e"/>
  <rect x="0" y="0" width="1200" height="6" fill="#e85d2a"/>
  <rect x="44" y="44" width="1112" height="542" fill="#171715" stroke="#2c2c29" stroke-width="2"/>
  <text x="72" y="102" fill="#e85d2a" font-family="IBM Plex Mono, monospace" font-size="20" font-weight="700" letter-spacing="2">MERIDIAN · GEOPOLITICAL INTELLIGENCE</text>
  <text x="1128" y="102" text-anchor="end" fill="#9e9d96" font-family="IBM Plex Mono, monospace" font-size="18">{event_date}</text>
  <rect x="72" y="132" width="230" height="36" fill="#232320" stroke="#2c2c29"/>
  <text x="88" y="156" fill="#f3f2ed" font-family="IBM Plex Mono, monospace" font-size="15" font-weight="600">{pillar}</text>
  <rect x="316" y="132" width="210" height="36" fill="#e85d2a"/>
  <text x="334" y="156" fill="#ffffff" font-family="IBM Plex Mono, monospace" font-size="15" font-weight="700">IMPACT {imp}/100</text>
  {title_svg}
  <line x1="72" y1="458" x2="1128" y2="458" stroke="#2c2c29" stroke-width="1"/>
  <text x="72" y="502" fill="#d4d3cc" font-family="IBM Plex Mono, monospace" font-size="20">{metric_line}</text>
  <text x="72" y="548" fill="#9e9d96" font-family="IBM Plex Mono, monospace" font-size="16">Zero-hallucination briefs · Interactive official charts · Live source receipts</text>
</svg>"""


# ---------------------------------------------------------------------------
# 7. Real 1200x630 PNG OpenGraph Share Card (WhatsApp / X / LinkedIn / Telegram)
# ---------------------------------------------------------------------------
def _load_pil_font(size: int, bold: bool = False):
    from PIL import ImageFont

    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
        ]
    )
    for fp in candidates:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def build_og_png_card(dossier: Dict[str, Any], top_metric: str = "") -> bytes:
    """Renders a crisp 1200x630 dark-editorial PNG OpenGraph card for social previews."""
    import io
    from PIL import Image, ImageDraw

    W, H = 1200, 630
    img = Image.new("RGB", (W, H), (15, 19, 24))
    draw = ImageDraw.Draw(img)

    # Top accent bar + inner Midnight Slate card frame
    draw.rectangle([(0, 0), (W, 8)], fill=(217, 79, 38))
    draw.rectangle([(44, 44), (W - 44, H - 44)], fill=(22, 28, 36), outline=(40, 50, 64), width=2)

    f_brand = _load_pil_font(20, bold=True)
    f_meta = _load_pil_font(18, bold=False)
    f_badge = _load_pil_font(16, bold=True)
    f_title = _load_pil_font(44, bold=True)
    f_metric = _load_pil_font(21, bold=False)
    f_foot = _load_pil_font(16, bold=False)

    pillar = str(dossier.get("pillar_label") or dossier.get("pillar", "")).upper()[:24]
    event_date = str(dossier.get("event_date") or "")[:10]
    imp = int(dossier.get("impact_score") or 0)
    src_cnt = int(dossier.get("source_count") or 1)
    title = str(dossier.get("title") or "Meridian World Intelligence Brief")
    metric_line = (top_metric[:76] if top_metric else f"Verified across {src_cnt} primary source(s) & official datasets")

    # Header masthead
    draw.text((76, 78), "MERIDIAN  |  WORLD INTELLIGENCE", fill=(238, 116, 80), font=f_brand)
    draw.text((W - 210, 80), event_date, fill=(184, 187, 178), font=f_meta)

    # Topic & Impact badges
    draw.rectangle([(76, 126), (320, 164)], fill=(35, 38, 33), outline=(65, 70, 62), width=1)
    draw.text((92, 136), pillar, fill=(232, 232, 226), font=f_badge)

    draw.rectangle([(336, 126), (546, 164)], fill=(184, 64, 27))
    draw.text((356, 136), f"IMPACT  {imp}/100", fill=(255, 255, 255), font=f_badge)

    # Wrapped 3-line bold headline
    wrapped = textwrap.wrap(title, width=36)[:3]
    if len(wrapped) == 3 and len(title) > sum(len(x) for x in wrapped) + 4:
        wrapped[2] = wrapped[2].rstrip(" .,:;") + "..."
    y = 205
    for ln in wrapped:
        draw.text((76, y), ln, fill=(243, 242, 237), font=f_title)
        y += 60

    # Bottom verified metric bar + footer
    draw.line([(76, 456), (W - 76, 456)], fill=(47, 51, 44), width=2)
    draw.text((76, 480), metric_line, fill=(232, 232, 226), font=f_metric)
    draw.text((76, 526), "Fact-checked briefs  ·  Live official data charts  ·  Compare countries", fill=(157, 160, 150), font=f_foot)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 8. Rabbit-Hole Interconnection & Programmatic SEO Country-Pair Slugs
# ---------------------------------------------------------------------------
TOP_SEO_COMPARE_PAIRS: Tuple[Tuple[str, str], ...] = (
    ("IND", "USA"), ("IND", "CHN"), ("USA", "CHN"), ("EUR", "RUS"), ("IND", "EUR"),
    ("IND", "RUS"), ("USA", "EUR"), ("IND", "PAK"), ("IND", "JPN"), ("USA", "JPN"),
    ("CHN", "JPN"), ("CHN", "TWN"), ("USA", "RUS"), ("GBR", "EUR"), ("IND", "GBR"),
    ("IND", "AUS"), ("IND", "SAU"), ("IND", "IRN"), ("IND", "ARE"), ("USA", "IRN"),
    ("ISR", "IRN"), ("RUS", "UKR"), ("USA", "BRA"), ("USA", "MEX"), ("USA", "CAN"),
    ("CHN", "RUS"), ("CHN", "EUR"), ("DEU", "FRA"), ("KOR", "JPN"), ("SAU", "IRN"),
)


def country_slug(iso3: str) -> str:
    nm = str(_cfg.COUNTRY_REGISTRY.get(iso3.upper(), {}).get("name", iso3)).lower()
    return nm.replace(" ", "-")


def compare_seo_path(iso_a: str, iso_b: str) -> str:
    return f"/compare/{country_slug(iso_a)}-vs-{country_slug(iso_b)}"


def resolve_compare_slug(pair_slug: str) -> Optional[Tuple[str, str]]:
    """Resolves 'india-vs-united-states' (or 'ind-vs-usa') -> ('IND', 'USA')."""
    s = str(pair_slug or "").strip().lower()
    if "-vs-" not in s:
        return None
    left, right = s.split("-vs-", 1)
    slug_to_iso: Dict[str, str] = {}
    for iso, meta in _cfg.COUNTRY_REGISTRY.items():
        slug_to_iso[iso.lower()] = iso
        slug_to_iso[str(meta["name"]).lower().replace(" ", "-")] = iso
    a = slug_to_iso.get(left.strip())
    b = slug_to_iso.get(right.strip())
    if a and b and a != b:
        return a, b
    return None


def find_connected_dossiers(
    dossier_id: int,
    countries: Sequence[str],
    pillar: str,
    *,
    limit: int = 3,
    db_path: str = "",
) -> List[Dict[str, Any]]:
    """Finds the top connected stories by shared countries + topic to keep readers exploring."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, slug, title, pillar, region, countries_json, event_date, impact_score, source_count
            FROM dossiers
            WHERE status = 'active' AND id != ?
            ORDER BY impact_score DESC, event_date DESC
            LIMIT 90
            """,
            (dossier_id,),
        ).fetchall()
    finally:
        conn.close()

    c_set = {str(c).upper() for c in (countries or []) if c}
    scored = []
    for r in rows:
        d = dict(r)
        try:
            dc = {str(x).upper() for x in json.loads(str(d.get("countries_json") or "[]"))}
        except Exception:
            dc = set()
        shared = len(c_set & dc)
        same_pil = 1 if str(d.get("pillar")) == pillar else 0
        rel_score = shared * 25 + same_pil * 12 + int(d.get("impact_score") or 0) * 0.25
        if shared == 0 and same_pil == 0:
            continue
        d["pillar_label"] = str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title()))
        d["countries"] = sorted(dc)[:3]
        d["shared_reason"] = (
            f"Shared: {', '.join(sorted(c_set & dc)[:2])}" if shared else d["pillar_label"]
        )
        scored.append((rel_score, d))

    scored.sort(key=lambda x: x[0], reverse=True)
    return [d for _, d in scored[:limit]]


def find_next_top_story(current_slug: str, *, db_path: str = "") -> Optional[Dict[str, Any]]:
    """Returns the next highest-impact active brief for seamless end-of-article reading."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        row = conn.execute(
            """
            SELECT slug, title, pillar, event_date, impact_score, source_count
            FROM dossiers
            WHERE status = 'active' AND slug != ?
            ORDER BY impact_score DESC, event_date DESC
            LIMIT 1
            """,
            (current_slug,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    d = dict(row)
    d["pillar_label"] = str(_cfg.PILLARS.get(str(d["pillar"]), {}).get("short", str(d["pillar"]).title()))
    return d


def build_social_post_text(
    dossier: Dict[str, Any],
    deep: Optional[Dict[str, Any]],
    story_numbers: Sequence[Dict[str, Any]],
    canonical_url: str = "",
) -> str:
    """Generates a ready-to-post X / LinkedIn / WhatsApp summary with verified numbers."""
    lines: List[str] = [
        f"{dossier.get('title', '')}",
        "",
    ]
    bottom = str((deep or {}).get("bottom_line") or "").strip()
    if bottom:
        lines.append(bottom)
        lines.append("")
    if story_numbers:
        lines.append("Key verified numbers:")
        for sn in list(story_numbers)[:3]:
            lines.append(f"- {sn.get('value', '')} ({sn.get('context', '')})")
        lines.append("")
    if canonical_url:
        lines.append(f"Full data brief & live charts: {canonical_url}")
    return "\n".join(lines).strip()


# ---------------------------------------------------------------------------
# 9. Live Wire, World Pulse Macro Bar & Inline SVG Mini Sparklines (Phase 17)
# ---------------------------------------------------------------------------
def format_relative_age(raw_ts: str) -> Tuple[str, bool]:
    """Formats ISO timestamp into crisp newsroom age ('14m ago', '3h ago', 'Today') + is_new flag (<6h)."""
    s = str(raw_ts or "").strip()
    if not s:
        return "Today", False
    if len(s) == 10 and s[4:5] == "-":
        s = f"{s}T00:00:00+00:00"
    elif s.endswith("Z"):
        s = f"{s[:-1]}+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        secs = max(0.0, (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).total_seconds())
        mins = int(secs // 60)
        if mins < 2:
            return "Just now", True
        if mins < 60:
            return f"{mins}m ago", True
        hrs = int(secs // 3600)
        if hrs < 6:
            return f"{hrs}h ago", True
        if hrs < 24:
            return f"{hrs}h ago", False
        days = int(hrs // 24)
        return (f"{days}d ago" if days <= 7 else s[:10]), False
    except Exception:
        return s[:10] or "Today", False


def build_live_wire_items(limit: int = 6, db_path: str = "") -> List[Dict[str, Any]]:
    """Returns the freshest active high-signal briefs for the top LIVE WIRE breaking strip."""
    db.init_db(db_path)
    conn = db.get_db_connection(db_path)
    try:
        rows = conn.execute(
            """
            SELECT slug, title, pillar, impact_score, event_date, updated_at, created_at
            FROM dossiers
            WHERE status = 'active' AND impact_score >= 30
            ORDER BY updated_at DESC, id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        if not rows:
            rows = conn.execute(
                """
                SELECT slug, title, pillar, impact_score, event_date, updated_at, created_at
                FROM dossiers
                WHERE status = 'active'
                ORDER BY updated_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    finally:
        conn.close()

    items: List[Dict[str, Any]] = []
    for r in rows:
        age_lbl, is_new = format_relative_age(str(r["updated_at"] or r["created_at"] or r["event_date"] or ""))
        items.append({
            "slug": str(r["slug"]),
            "title": str(r["title"]),
            "pillar": str(r["pillar"]),
            "pillar_label": str(_cfg.PILLARS.get(str(r["pillar"]), {}).get("short", str(r["pillar"]).title())),
            "impact_score": int(r["impact_score"] or 0),
            "age_label": age_lbl,
            "is_new": is_new,
        })
    return items


def refresh_live_macro_pulse(db_path: str = "", timeout: int = 8) -> List[Dict[str, str]]:
    """
    Fetches live daily macro tickers (Brent Crude, Gold, USD/INR, US 10Y Yield) from free,
    no-key public feeds (Frankfurter ECB FX + Yahoo Finance v8 chart JSON) and persists them
    into SQLite `api_cache` so homepage renders read them in <1ms with zero live HTTP calls.
    """
    import requests as _req
    from connectors import cache_set

    tiles: Dict[str, Dict[str, str]] = {}
    hdr = {"User-Agent": "Mozilla/5.0 (compatible; Meridian/1.0)"}

    def _fetch_yahoo_quote(symbol: str) -> Optional[Tuple[float, float]]:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=5d&interval=1d"
            r = _req.get(url, headers=hdr, timeout=timeout)
            if r.status_code != 200:
                return None
            meta = (r.json().get("chart", {}).get("result") or [{}])[0].get("meta") or {}
            price = meta.get("regularMarketPrice")
            prev = meta.get("chartPreviousClose") or meta.get("previousClose")
            if price is None:
                return None
            p_f = float(price)
            pct = ((p_f - float(prev)) / float(prev) * 100.0) if prev and float(prev) > 0 else 0.0
            return p_f, pct
        except Exception:
            return None

    brent = _fetch_yahoo_quote("BZ=F")
    if brent:
        p, pct = brent
        tiles["brent"] = {
            "label": "Brent Oil",
            "value": f"${p:.2f}",
            "delta": f"{pct:+.1f}%" if abs(pct) >= 0.05 else "",
            "sub": "Live Daily",
            "url": "/?pillar=energy",
        }

    gold = _fetch_yahoo_quote("GC=F")
    if gold:
        p, pct = gold
        tiles["gold"] = {
            "label": "Gold",
            "value": f"${p:,.0f}",
            "delta": f"{pct:+.1f}%" if abs(pct) >= 0.05 else "",
            "sub": "Live Daily",
            "url": "/?pillar=energy",
        }

    try:
        fx_r = _req.get(
            "https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR,EUR",
            headers=hdr,
            timeout=timeout,
        )
        if fx_r.status_code == 200:
            fx_data = fx_r.json()
            rates = fx_data.get("rates") or {}
            fx_date = str(fx_data.get("date") or "ECB FX")
            if rates.get("INR"):
                tiles["usdinr"] = {
                    "label": "USD / INR",
                    "value": f"₹{float(rates['INR']):.2f}",
                    "delta": "",
                    "sub": fx_date,
                    "url": "/compare/india-vs-united-states",
                }
            if rates.get("EUR"):
                eur_usd = 1.0 / float(rates["EUR"]) if float(rates["EUR"]) > 0 else 0.0
                if eur_usd > 0:
                    tiles["eurusd"] = {
                        "label": "EUR / USD",
                        "value": f"${eur_usd:.3f}",
                        "delta": "",
                        "sub": fx_date,
                        "url": "/compare/united-states-vs-european-union",
                    }
    except Exception:
        pass

    us10y = _fetch_yahoo_quote("%5ETNX")
    if us10y:
        p, pct = us10y
        tiles["us10y"] = {
            "label": "US 10Y",
            "value": f"{p:.2f}%",
            "delta": "",
            "sub": "Treasury",
            "url": "/?pillar=sanctions",
        }

    ordered = [tiles[k] for k in ("brent", "gold", "usdinr", "us10y", "eurusd") if k in tiles]
    if ordered:
        cache_set(
            "live_macro_pulse",
            "macro_pulse",
            ordered,
            "https://api.frankfurter.dev/v1/latest",
            ttl_hours=6,
            db_path=db_path,
        )
    return ordered


def build_world_pulse_bar(db_path: str = "") -> List[Dict[str, str]]:
    """
    Zero-latency (<2ms) live macro bar read strictly from SQLite api_cache (live daily markets)
    + stored official facts, returning up to 5 verified macro/chokepoint tiles.
    """
    from connectors import cache_get

    db.init_db(db_path)
    live_entry = cache_get("live_macro_pulse", db_path=db_path)
    live_cached = live_entry[0] if isinstance(live_entry, tuple) and live_entry else None
    live_tiles: List[Dict[str, str]] = []
    if isinstance(live_cached, list):
        for item in live_cached[:4]:
            if isinstance(item, dict) and item.get("label") and item.get("value"):
                live_tiles.append(item)

    if len(live_tiles) >= 4:
        return live_tiles[:4]

    conn = db.get_db_connection(db_path)
    try:
        fact_rows = conn.execute(
            """
            SELECT metric_name, metric_value, period, dataset_name
            FROM dossier_facts
            ORDER BY fetched_at DESC, id DESC
            LIMIT 250
            """
        ).fetchall()
    finally:
        conn.close()

    found: Dict[str, Dict[str, str]] = {}
    for r in fact_rows:
        nm = str(r["metric_name"] or "")
        nml = nm.lower()
        val = str(r["metric_value"] or "").strip()
        per = str(r["period"] or "").strip()
        if not val:
            continue
        if "brent" not in found and "brent" in nml:
            found["brent"] = {
                "label": "Brent Crude",
                "value": val,
                "sub": per or "World Bank",
                "url": "/?pillar=energy",
            }
        elif "usdinr" not in found and ("usd/inr" in nml or "usd to inr" in nml or ("inr" in nml and "exchange" in nml)):
            found["usdinr"] = {
                "label": "USD / INR",
                "value": val,
                "sub": per or "ECB FX",
                "url": "/compare/india-vs-united-states",
            }
        elif "usdeur" not in found and ("usd/eur" in nml or "eur/usd" in nml or ("eur" in nml and "exchange" in nml)):
            found["usdeur"] = {
                "label": "USD / EUR",
                "value": val,
                "sub": per or "ECB FX",
                "url": "/compare/united-states-vs-european-union",
            }
        elif "hormuz" not in found and "hormuz" in nml:
            found["hormuz"] = {
                "label": "Strait of Hormuz",
                "value": val.split("(")[0].strip(),
                "sub": per or "IMF PortWatch",
                "url": "/map",
            }
        elif "mandeb" not in found and ("mandeb" in nml or "suez" in nml):
            found["mandeb"] = {
                "label": "Red Sea / Suez",
                "value": val.split("(")[0].strip(),
                "sub": per or "IMF PortWatch",
                "url": "/map",
            }
        elif "trade_top" not in found and ("goods trade" in nml or "exports to" in nml) and "$" in val:
            found["trade_top"] = {
                "label": nm[:22].rstrip(),
                "value": val,
                "sub": per or "WITS",
                "url": "/compare/india-vs-united-states",
            }

    order = ("brent", "usdinr", "usdeur", "hormuz", "mandeb", "trade_top")
    existing_labels = {t["label"].lower() for t in live_tiles}
    for k in order:
        if k in found and found[k]["label"].lower() not in existing_labels:
            live_tiles.append(found[k])
        if len(live_tiles) >= 4:
            break
    return live_tiles[:4]


def build_inline_sparkline_svg(series_json: str) -> Optional[Dict[str, str]]:
    """
    Converts a verified chart's first numeric series into a crisp, zero-JS inline SVG sparkline
    (strictly float-formatted coordinates — zero untrusted text interpolated).
    """
    try:
        series = json.loads(series_json) if isinstance(series_json, str) else series_json
    except Exception:
        return None
    if not isinstance(series, list) or not series:
        return None

    pts_raw = (series[0] or {}).get("points") or []
    vals: List[float] = []
    for pt in pts_raw:
        if isinstance(pt, dict) and pt.get("y") is not None:
            try:
                vals.append(float(pt["y"]))
            except Exception:
                continue
    if len(vals) < 3:
        return None

    # Downsample gracefully if a daily series has many points
    if len(vals) > 28:
        step = max(1, len(vals) // 28)
        vals = vals[::step] + ([vals[-1]] if (len(vals) - 1) % step != 0 else [])

    lo, hi = min(vals), max(vals)
    span = (hi - lo) if hi > lo else 1.0
    w, h, pad = 96.0, 26.0, 3.0
    n = len(vals)
    coords: List[str] = []
    last_x, last_y = pad, h / 2.0
    for idx, v in enumerate(vals):
        x = pad + (idx / max(1, n - 1)) * (w - 2 * pad)
        y = (h - pad) - ((v - lo) / span) * (h - 2 * pad)
        coords.append(f"{x:.1f},{y:.1f}")
        last_x, last_y = x, y

    first_v, last_v = vals[0], vals[-1]
    if abs(first_v) > 1e-9:
        pct = ((last_v - first_v) / abs(first_v)) * 100.0
        delta = f"{pct:+.1f}%"
        direction = "up" if pct > 0.3 else ("down" if pct < -0.3 else "flat")
    else:
        delta = ""
        direction = "flat"

    svg = (
        f'<svg class="spark-svg spark-{direction}" width="96" height="26" viewBox="0 0 96 26" '
        f'aria-hidden="true" focusable="false">'
        f'<polyline fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" '
        f'stroke-linejoin="round" points="{" ".join(coords)}"/>'
        f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="2.4" fill="currentColor"/>'
        f'</svg>'
    )
    return {"svg": svg, "delta": delta, "direction": direction}
