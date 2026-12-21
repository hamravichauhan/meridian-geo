"""
Meridian — Story-Adaptive Auditable Fact & Chart Builder.

Selects the exact best official API datasets and chart order for EACH specific
geopolitical story (using `visuals.detect_story_topics`), capped at 3 high-relevance
charts per brief with zero forced irrelevant graphs on pure diplomatic stories.
"""

import json
from typing import Any, Dict, List

import config as _cfg
import visuals
from connectors.bis import fetch_bis_policy_rates
from connectors.commodities import fetch_commodity_prices, fetch_fx_series
from connectors.comtrade import fetch_bilateral_trade
from connectors.imf import fetch_imf_indicator
from connectors.portwatch import fetch_chokepoint_transits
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


def _build_country_comparison_bar(series_list: List[Dict[str, Any]], metric_label: str) -> List[Dict[str, Any]]:
    """Converts multi-country time series into a latest-year side-by-side comparison bar series."""
    pts = []
    for s in series_list:
        s_pts = s.get("points") or []
        if s_pts:
            pts.append({"x": str(s.get("name", "")), "y": s_pts[-1]["y"]})
    if len(pts) < 2:
        return []
    return [{"name": metric_label, "points": pts}]


def _compute_chart_insight(series: List[Dict[str, Any]], unit: str, fallback: str) -> str:
    """
    FT/Economist-style deterministic 'So What?' takeaway caption computed strictly from
    the chart's own verified start/end values (zero hallucination).
    """
    if not series:
        return fallback
    u_sfx = "%" if unit in ("%", "% of GDP") else (f" {unit}" if unit and "Index" not in unit else "")
    is_idx = "Index" in str(unit or "")

    # Horizontal comparison bar (single series with country categories)
    if len(series) == 1:
        pts = series[0].get("points") or []
        if len(pts) >= 2:
            # Check if x labels are non-date categories (country comparison)
            if not str(pts[0].get("x", ""))[:4].isdigit():
                ranked = sorted(pts, key=lambda p: float(p.get("y", 0)), reverse=True)
                hi, lo = ranked[0], ranked[-1]
                return f"Latest comparison: {hi['x']} leads at {hi['y']}{u_sfx} vs. {lo['x']} at {lo['y']}{u_sfx}."
            first, last = pts[0], pts[-1]
            try:
                y0, y1 = float(first["y"]), float(last["y"])
                delta = y1 - y0
                sign = "+" if delta >= 0 else ""
                if is_idx:
                    return f"{series[0]['name']} moved {sign}{delta:.1f}% since {first['x']} (index {y1:.1f} as of {last['x']})."
                pct = f" ({sign}{(delta / abs(y0)) * 100:.1f}%)" if abs(y0) > 1e-6 else ""
                return f"{series[0]['name']} moved from {y0:g}{u_sfx} ({first['x']}) to {y1:g}{u_sfx} ({last['x']}){pct}."
            except Exception:
                return fallback
        return fallback

    # Multi-series time trend: highlight leader vs laggard + biggest mover
    latest_vals = []
    for s in series:
        pts = s.get("points") or []
        if len(pts) >= 2:
            try:
                y0, y1 = float(pts[0]["y"]), float(pts[-1]["y"])
                latest_vals.append((str(s.get("name", "")), y0, y1, str(pts[0]["x"]), str(pts[-1]["x"])))
            except Exception:
                continue
    if len(latest_vals) >= 2:
        ranked = sorted(latest_vals, key=lambda t: t[2], reverse=True)
        hi, lo = ranked[0], ranked[-1]
        if is_idx:
            d_hi = hi[2] - 100.0
            d_lo = lo[2] - 100.0
            s_hi = "+" if d_hi >= 0 else ""
            s_lo = "+" if d_lo >= 0 else ""
            return f"Indexed since {hi[3]} (=100): {hi[0]} is at {hi[2]:.1f} ({s_hi}{d_hi:.1f}%) vs. {lo[0]} at {lo[2]:.1f} ({s_lo}{d_lo:.1f}%)."
        delta_hi = hi[2] - hi[1]
        s_hi = "+" if delta_hi >= 0 else ""
        return (
            f"Latest spread ({hi[4]}): {hi[0]} at {hi[2]:g}{u_sfx} ({s_hi}{delta_hi:.1f} since {hi[3]}) "
            f"vs. {lo[0]} at {lo[2]:g}{u_sfx}."
        )
    return fallback


def enrich_dossier_facts_and_charts(dossier_id: int, *, db_path: str = "") -> Dict[str, int]:
    """
    Story-adaptive enrichment: detects exact topic of the brief's headline/sources,
    fetches the most directly relevant official datasets first, caps at 3 crisp charts,
    and avoids forcing irrelevant charts on pure diplomatic briefs.
    """
    init_db(db_path)
    conn = get_db_connection(db_path)
    try:
        row = conn.execute(
            "SELECT id, title, pillar, countries_json, event_date FROM dossiers WHERE id = ? LIMIT 1",
            (dossier_id,),
        ).fetchone()
        arts = [
            dict(r)
            for r in conn.execute(
                "SELECT title, summary FROM articles WHERE dossier_id = ? LIMIT 6",
                (dossier_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    if not row:
        return {"facts_written": 0, "charts_written": 0}

    title = str(row["title"] or "")
    pillar = str(row["pillar"])
    event_date = str(row["event_date"] or "")[:10]
    summary_blob = " ".join(str(a.get("summary") or "") for a in arts[:3])
    try:
        countries = [str(c).upper() for c in json.loads(str(row["countries_json"] or "[]")) if c]
    except Exception:
        countries = []

    topics = visuals.detect_story_topics(title, summary_blob, pillar=pillar)
    facts: List[Dict[str, Any]] = []
    charts: List[Dict[str, Any]] = []
    added_keys = set()

    def _add_chart(ch: Dict[str, Any]) -> None:
        if len(charts) >= 3 or not ch.get("series"):
            return
        ck = ch["chart_key"]
        if ck not in added_keys:
            added_keys.add(ck)
            ch["subtitle"] = _compute_chart_insight(
                ch["series"], str(ch.get("unit") or ""), str(ch.get("subtitle") or "")
            )
            charts.append(ch)

    # Pure diplomatic / administrative story -> no forced irrelevant chart!
    if topics == ["pure_diplomacy"] and not visuals.detect_chokepoints(title, summary_blob):
        now_iso = utc_now_iso()
        conn = get_db_connection(db_path)
        try:
            conn.execute("DELETE FROM dossier_facts WHERE dossier_id = ?", (dossier_id,))
            conn.execute("DELETE FROM dossier_charts WHERE dossier_id = ?", (dossier_id,))
            conn.commit()
        finally:
            conn.close()
        return {"facts_written": 0, "charts_written": 0}

    target_countries = countries[:3] if countries else ["USA", "IND", "CHN"]

    # Live IMF PortWatch maritime chokepoint transits when a strategic strait/canal is named
    chokepoints = visuals.detect_chokepoints(title, summary_blob)
    for cp in chokepoints[:1]:
        pw = fetch_chokepoint_transits(cp, days=60, db_path=db_path)
        facts.extend(pw["facts"])
        _add_chart({
            "chart_key": f"portwatch_{cp}",
            "title": f"{pw['chokepoint']} — Daily Vessel & Tanker Transits",
            "subtitle": "Live daily ship transit counts (IMF PortWatch Chokepoints)",
            "chart_type": "line",
            "unit": "ships/day",
            "series": pw["series"],
            "dataset_name": pw["dataset_name"],
            "source_url": pw["source_url"],
        })

    # Fetch datasets in EXACT priority order of the story's detected topics
    for topic in topics[:2]:
        if topic == "oil":
            comm = fetch_commodity_prices(("CRUDE_BRENT", "CRUDE_WTI"), months=60, db_path=db_path)
            facts.extend(comm["facts"])
            _add_chart({
                "chart_key": "crude_oil_5y",
                "title": "Brent & WTI Crude Oil (5-Year Monthly)",
                "subtitle": "World Bank Commodity Markets official spot prices",
                "chart_type": "line",
                "unit": "USD/bbl",
                "series": comm["series"],
                "dataset_name": comm["dataset_name"],
                "source_url": comm["source_url"],
            })
            wb_en = fetch_worldbank_indicator(target_countries, "EG.IMP.CONS.ZS", db_path=db_path)
            facts.extend(wb_en["facts"])
            comp = _build_country_comparison_bar(wb_en["series"], "Net Energy Imports (% of Use)")
            _add_chart({
                "chart_key": "energy_import_dep",
                "title": "Net Energy Import Dependency Comparison",
                "subtitle": "Positive values indicate net energy importers (% of energy use)",
                "chart_type": "bar",
                "unit": "%",
                "series": comp or wb_en["series"],
                "dataset_name": wb_en["dataset_name"],
                "source_url": wb_en["source_url"],
            })

        elif topic == "lng":
            comm = fetch_commodity_prices(("NGAS_EUR", "NGAS_JP"), months=60, db_path=db_path)
            facts.extend(comm["facts"])
            _add_chart({
                "chart_key": "lng_natgas_5y",
                "title": "European Natural Gas vs. Japan LNG (5-Year)",
                "subtitle": "World Bank Pink Sheet monthly benchmarks",
                "chart_type": "line",
                "unit": "USD/mmbtu",
                "series": comm["series"],
                "dataset_name": comm["dataset_name"],
                "source_url": comm["source_url"],
            })

        elif topic in ("gold", "copper", "wheat"):
            code_map = {"gold": ("GOLD", "Gold Spot Price (5-Year)", "USD/troy oz"),
                        "copper": ("COPPER", "Copper Spot Price (5-Year)", "USD/mt"),
                        "wheat": ("WHEAT_US_HRW", "Global Wheat Price Benchmark (5-Year)", "USD/mt")}
            c_code, c_title, c_unit = code_map[topic]
            comm = fetch_commodity_prices((c_code,), months=60, db_path=db_path)
            facts.extend(comm["facts"])
            _add_chart({
                "chart_key": f"commodity_{topic}_5y",
                "title": c_title,
                "subtitle": "World Bank Commodity Markets official monthly series",
                "chart_type": "area",
                "unit": c_unit,
                "series": comm["series"],
                "dataset_name": comm["dataset_name"],
                "source_url": comm["source_url"],
            })

        elif topic == "bilateral_trade":
            if len(target_countries) >= 2:
                ct = fetch_bilateral_trade(target_countries[0], target_countries[1], db_path=db_path)
                facts.extend(ct["facts"])
                _add_chart({
                    "chart_key": "bilateral_trade",
                    "title": ct.get("title", "Bilateral Merchandise Trade"),
                    "subtitle": "Annual official exports & imports (USD Billions)",
                    "chart_type": "bar",
                    "unit": ct.get("unit", "USD Billions"),
                    "series": ct["series"],
                    "dataset_name": ct["dataset_name"],
                    "source_url": ct["source_url"],
                })
            wb_tr = fetch_worldbank_indicator(target_countries, "NE.TRD.GNFS.ZS", db_path=db_path)
            facts.extend(wb_tr["facts"])
            # Only plot Trade Openness when comparing >= 2 countries (no lonely 1-line filler!)
            if len(wb_tr["series"]) >= 2 or len(target_countries) == 1:
                _add_chart({
                    "chart_key": "trade_pct_gdp",
                    "title": "Trade Openness (% of GDP)",
                    "subtitle": "Goods & services trade exposure relative to GDP",
                    "chart_type": "line",
                    "unit": "%",
                    "series": wb_tr["series"],
                    "dataset_name": wb_tr["dataset_name"],
                    "source_url": wb_tr["source_url"],
                })

        elif topic == "rates_inflation":
            bis = fetch_bis_policy_rates(target_countries, db_path=db_path)
            facts.extend(bis["facts"])
            _add_chart({
                "chart_key": "bis_policy_rates",
                "title": "Central Bank Policy Interest Rates (5-Year)",
                "subtitle": "Official monthly policy rates (BIS)",
                "chart_type": "line",
                "unit": "%",
                "series": bis["series"],
                "dataset_name": bis["dataset_name"],
                "source_url": bis["source_url"],
            })
            imf_inf = fetch_imf_indicator(target_countries, "PCPIPCH", db_path=db_path)
            facts.extend(imf_inf["facts"])
            _add_chart({
                "chart_key": "imf_inflation",
                "title": "Consumer Price Inflation Rate (%)",
                "subtitle": "IMF World Economic Outlook",
                "chart_type": "line",
                "unit": "%",
                "series": imf_inf["series"],
                "dataset_name": imf_inf["dataset_name"],
                "source_url": imf_inf["source_url"],
            })

        elif topic == "sanctions_debt":
            sanc = fetch_sanctions_snapshot(target_countries, db_path=db_path)
            facts.extend(sanc["facts"])
            imf_debt = fetch_imf_indicator(target_countries, "GGXWDG_NGDP", db_path=db_path)
            facts.extend(imf_debt["facts"])
            _add_chart({
                "chart_key": "sovereign_debt_gdp",
                "title": "General Government Gross Debt (% of GDP)",
                "subtitle": "IMF WEO realized & projected trajectory",
                "chart_type": "line",
                "unit": "%",
                "series": imf_debt["series"],
                "dataset_name": imf_debt["dataset_name"],
                "source_url": imf_debt["source_url"],
            })
            bis = fetch_bis_policy_rates(target_countries, db_path=db_path)
            facts.extend(bis["facts"])
            _add_chart({
                "chart_key": "bis_policy_rates",
                "title": "Central Bank Policy Rates (5-Year)",
                "subtitle": "Official monthly policy rates (BIS)",
                "chart_type": "line",
                "unit": "%",
                "series": bis["series"],
                "dataset_name": bis["dataset_name"],
                "source_url": bis["source_url"],
            })

        elif topic == "defense_military":
            wb_mil = fetch_worldbank_indicator(target_countries, "MS.MIL.XPND.GD.ZS", db_path=db_path)
            facts.extend(wb_mil["facts"])
            comp = _build_country_comparison_bar(wb_mil["series"], "Military Expenditure (% of GDP)")
            if comp:
                _add_chart({
                    "chart_key": "military_exp_compare",
                    "title": "Military Expenditure Comparison (% of GDP)",
                    "subtitle": "Latest official defense spending share of GDP (World Bank / SIPRI)",
                    "chart_type": "bar",
                    "unit": "% of GDP",
                    "series": comp,
                    "dataset_name": wb_mil["dataset_name"],
                    "source_url": wb_mil["source_url"],
                })
            # Only show military trend if we actually have >= 2 countries or a single-country defense budget story
            if len(wb_mil["series"]) >= 2 or len(target_countries) == 1:
                _add_chart({
                    "chart_key": "military_exp_trend",
                    "title": "Military Expenditure Trend (% of GDP)",
                    "subtitle": "Multi-year defense spending trajectory",
                    "chart_type": "line",
                    "unit": "%",
                    "series": wb_mil["series"],
                    "dataset_name": wb_mil["dataset_name"],
                    "source_url": wb_mil["source_url"],
                })

    # Secondary FX context ONLY for currency/rates/sanctions/trade stories where FX genuinely matters
    fx_relevant = any(t in ("rates_inflation", "sanctions_debt", "bilateral_trade") for t in topics[:2])
    if len(charts) < 3 and fx_relevant:
        currencies = _extract_currencies(target_countries)
        if currencies:
            fx = fetch_fx_series(currencies, years=5, base="USD", db_path=db_path)
            facts.extend(fx["facts"])
            _add_chart({
                "chart_key": "fx_5y_trend",
                "title": fx.get("title", "FX Trend (5-Year)"),
                "subtitle": "ECB reference rates via Frankfurter",
                "chart_type": "line",
                "unit": fx.get("unit", "per USD"),
                "series": fx["series"],
                "dataset_name": fx["dataset_name"],
                "source_url": fx["source_url"],
            })

    # Secondary IMF GDP Growth ONLY for macro/trade/sanctions stories if still under 2 charts (no filler on defense/diplomacy)
    macro_relevant = any(t in ("bilateral_trade", "rates_inflation", "sanctions_debt") for t in topics[:2])
    if len(charts) < 2 and macro_relevant and len(target_countries) >= 2:
        imf_gdp = fetch_imf_indicator(target_countries, "NGDP_RPCH", db_path=db_path)
        facts.extend(imf_gdp["facts"])
        if len(imf_gdp["series"]) >= 2:
            _add_chart({
                "chart_key": "imf_gdp_growth",
                "title": "Real GDP Growth Trajectory (%)",
                "subtitle": "IMF World Economic Outlook",
                "chart_type": "line",
                "unit": "%",
                "series": imf_gdp["series"],
                "dataset_name": imf_gdp["dataset_name"],
                "source_url": imf_gdp["source_url"],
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
        conn.execute("DELETE FROM dossier_charts WHERE dossier_id = ?", (dossier_id,))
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
        for ch in charts[:3]:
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

    return {"facts_written": len(deduped_facts), "charts_written": min(3, len(charts))}
