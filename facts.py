"""
Meridian — Auditable Fact & Number Sheet + Pre-Computed Chart Series Builder.

Orchestrates free official API connectors per dossier pillar and persists
100% API-sourced facts (`dossier_facts`) and theme-ready chart series (`dossier_charts`).
"""

import json
from typing import Any, Dict, List

import config as _cfg
from connectors.bis import fetch_bis_policy_rates
from connectors.commodities import fetch_commodity_prices, fetch_fx_series
from connectors.comtrade import fetch_bilateral_trade
from connectors.imf import fetch_imf_indicator
from connectors.sanctions import fetch_sanctions_snapshot
from connectors.worldbank import fetch_worldbank_indicator
from db import get_db_connection, init_db, utc_now_iso


def _extract_currencies(countries: List[str]) -> List[str]:
    out: List[str] = []
    for iso in countries:
        cur = str(_cfg.COUNTRY_REGISTRY.get(iso, {}).get("currency", ""))
        if cur and cur != "USD" and cur not in out:
            out.append(cur)
    return out[:3]


def _upsert_chart(
    conn,
    dossier_id: int,
    chart_key: str,
    title: str,
    subtitle: str,
    chart_type: str,
    unit: str,
    event_date: str,
    series: List[Dict[str, Any]],
    dataset_name: str,
    source_url: str,
    now_iso: str,
) -> None:
    if not series:
        return
    conn.execute(
        """
        INSERT INTO dossier_charts (
            dossier_id, chart_key, title, subtitle, chart_type, unit,
            event_date, series_json, dataset_name, source_url, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(dossier_id, chart_key) DO UPDATE SET
            title = excluded.title,
            subtitle = excluded.subtitle,
            chart_type = excluded.chart_type,
            unit = excluded.unit,
            event_date = excluded.event_date,
            series_json = excluded.series_json,
            dataset_name = excluded.dataset_name,
            source_url = excluded.source_url,
            updated_at = excluded.updated_at
        """,
        (
            dossier_id,
            chart_key,
            title,
            subtitle,
            chart_type,
            unit,
            event_date,
            json.dumps(series),
            dataset_name,
            source_url,
            now_iso,
        ),
    )


def enrich_dossier_facts_and_charts(dossier_id: int, *, db_path: str = "") -> Dict[str, int]:
    """
    Fetches official pillar-appropriate datasets for a dossier and replaces its
    `dossier_facts` and `dossier_charts` rows atomically.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT id, pillar, countries_json, event_date FROM dossiers WHERE id = ? LIMIT 1",
            (dossier_id,),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return {"facts_written": 0, "charts_written": 0}

    pillar = str(row["pillar"])
    event_date = str(row["event_date"] or "")[:10]
    try:
        countries = [str(c).upper() for c in json.loads(str(row["countries_json"] or "[]")) if c]
    except Exception:
        countries = []
    if not countries:
        countries = ["USA", "IND", "CHN"]

    facts: List[Dict[str, Any]] = []
    charts: List[Dict[str, Any]] = []

    # 1. Pillar-specific primary connectors
    if pillar == "trade":
        if len(countries) >= 2:
            ct = fetch_bilateral_trade(countries[0], countries[1], db_path=db_path)
            facts.extend(ct["facts"])
            if ct["series"]:
                charts.append({
                    "chart_key": "bilateral_trade",
                    "title": ct.get("title", "Bilateral Merchandise Trade"),
                    "subtitle": "Annual official goods trade (USD Billions)",
                    "chart_type": "bar",
                    "unit": ct.get("unit", "USD Billions"),
                    "series": ct["series"],
                    "dataset_name": ct["dataset_name"],
                    "source_url": ct["source_url"],
                })
        wb_trade = fetch_worldbank_indicator(countries[:3], "NE.TRD.GNFS.ZS", db_path=db_path)
        facts.extend(wb_trade["facts"])
        if wb_trade["series"]:
            charts.append({
                "chart_key": "trade_pct_gdp",
                "title": "Trade Openness (% of GDP)",
                "subtitle": "Merchandise + services trade share of GDP",
                "chart_type": "line",
                "unit": "%",
                "series": wb_trade["series"],
                "dataset_name": wb_trade["dataset_name"],
                "source_url": wb_trade["source_url"],
            })

    elif pillar == "energy":
        comm = fetch_commodity_prices(("CRUDE_BRENT", "NGAS_EUR"), months=60, db_path=db_path)
        facts.extend(comm["facts"])
        if comm["series"]:
            charts.append({
                "chart_key": "energy_commodities_5y",
                "title": "Brent Crude & EU Natural Gas (5-Year Monthly)",
                "subtitle": "World Bank Pink Sheet official spot prices",
                "chart_type": "line",
                "unit": comm.get("unit", "USD"),
                "series": comm["series"],
                "dataset_name": comm["dataset_name"],
                "source_url": comm["source_url"],
            })
        wb_en = fetch_worldbank_indicator(countries[:3], "EG.IMP.CONS.ZS", db_path=db_path)
        facts.extend(wb_en["facts"])
        if wb_en["series"]:
            charts.append({
                "chart_key": "energy_import_dep",
                "title": "Net Energy Import Dependency (% of Energy Use)",
                "subtitle": "Positive values indicate net energy importers",
                "chart_type": "bar",
                "unit": "%",
                "series": wb_en["series"],
                "dataset_name": wb_en["dataset_name"],
                "source_url": wb_en["source_url"],
            })

    elif pillar == "sanctions":
        sanc = fetch_sanctions_snapshot(countries[:3], db_path=db_path)
        facts.extend(sanc["facts"])
        imf_debt = fetch_imf_indicator(countries[:3], "GGXWDG_NGDP", db_path=db_path)
        facts.extend(imf_debt["facts"])
        if imf_debt["series"]:
            charts.append({
                "chart_key": "sovereign_debt_gdp",
                "title": "General Government Gross Debt (% of GDP)",
                "subtitle": "IMF WEO realized & projected trajectory",
                "chart_type": "line",
                "unit": "%",
                "series": imf_debt["series"],
                "dataset_name": imf_debt["dataset_name"],
                "source_url": imf_debt["source_url"],
            })

    elif pillar == "defense":
        wb_mil = fetch_worldbank_indicator(countries[:3], "MS.MIL.XPND.GD.ZS", db_path=db_path)
        facts.extend(wb_mil["facts"])
        if wb_mil["series"]:
            charts.append({
                "chart_key": "military_exp_gdp",
                "title": "Military Expenditure (% of GDP)",
                "subtitle": "SIPRI / World Bank WDI official series",
                "chart_type": "line",
                "unit": "%",
                "series": wb_mil["series"],
                "dataset_name": wb_mil["dataset_name"],
                "source_url": wb_mil["source_url"],
            })

    # 2. Cross-pillar macro & FX context (IMF Real GDP Growth + ECB FX)
    imf_gdp = fetch_imf_indicator(countries[:3], "NGDP_RPCH", db_path=db_path)
    facts.extend(imf_gdp["facts"])
    if imf_gdp["series"]:
        charts.append({
            "chart_key": "imf_gdp_growth",
            "title": "Real GDP Growth Trajectory (%)",
            "subtitle": "IMF World Economic Outlook",
            "chart_type": "line",
            "unit": "%",
            "series": imf_gdp["series"],
            "dataset_name": imf_gdp["dataset_name"],
            "source_url": imf_gdp["source_url"],
        })

    currencies = _extract_currencies(countries)
    if currencies:
        fx = fetch_fx_series(currencies, years=5, base="USD", db_path=db_path)
        facts.extend(fx["facts"])
        if fx["series"]:
            charts.append({
                "chart_key": "fx_5y_trend",
                "title": fx.get("title", "FX Trend (5-Year)"),
                "subtitle": "ECB reference rates via Frankfurter",
                "chart_type": "line",
                "unit": fx.get("unit", "per USD"),
                "series": fx["series"],
                "dataset_name": fx["dataset_name"],
                "source_url": fx["source_url"],
            })

    # Central bank policy rates (BIS) for sanctions/currency & macro briefs
    if pillar in ("sanctions", "trade"):
        bis = fetch_bis_policy_rates(countries[:3], db_path=db_path)
        facts.extend(bis["facts"])
        if bis["series"]:
            charts.append({
                "chart_key": "bis_policy_rates",
                "title": bis.get("title", "Central Bank Policy Interest Rates"),
                "subtitle": "Official monthly policy rates (BIS)",
                "chart_type": "line",
                "unit": "%",
                "series": bis["series"],
                "dataset_name": bis["dataset_name"],
                "source_url": bis["source_url"],
            })

    # Deduplicate facts by (metric_name, period)
    deduped_facts: List[Dict[str, Any]] = []
    seen_keys = set()
    for f in facts:
        k = (str(f.get("metric_name", "")), str(f.get("period", "")))
        if k not in seen_keys:
            seen_keys.add(k)
            deduped_facts.append(f)

    now_iso = utc_now_iso()
    conn = get_db_connection(db_path)
    try:
        conn.execute("DELETE FROM dossier_facts WHERE dossier_id = ?", (dossier_id,))
        for f in deduped_facts:
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit,
                    period, country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dossier_id,
                    str(f["metric_name"]),
                    str(f["metric_value"]),
                    f.get("raw_value"),
                    str(f.get("unit", "")),
                    str(f.get("period", "")),
                    str(f.get("country_iso3", "")),
                    str(f["dataset_name"]),
                    str(f["source_url"]),
                    now_iso,
                ),
            )
        for ch in charts:
            _upsert_chart(
                conn,
                dossier_id=dossier_id,
                chart_key=ch["chart_key"],
                title=ch["title"],
                subtitle=ch["subtitle"],
                chart_type=ch["chart_type"],
                unit=ch["unit"],
                event_date=event_date,
                series=ch["series"],
                dataset_name=ch["dataset_name"],
                source_url=ch["source_url"],
                now_iso=now_iso,
            )
        conn.commit()
    finally:
        conn.close()

    return {"facts_written": len(deduped_facts), "charts_written": len(charts)}
