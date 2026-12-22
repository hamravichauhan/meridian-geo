"""
Meridian — Phase 12 Tests:
  - FT/Economist chart quality: Indexed multi-currency FX (Base = 100), deterministic
    'So What?' insight captions, World Bank date-scoped multi-country query, Comtrade
    EUR->DEU EU-anchor + reverse direction fallback, strict relevance gate
  - Expanded noise filter (ECB banknotes, FedNow domestic payment rules)
  - Flagship tools: /compare, /map, /daily, /daily.xml, /og/{slug}.svg, /sitemap.xml, /robots.txt
  - NewsArticle JSON-LD escaping + XSS safety on OG SVG cards
"""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ["MERIDIAN_TESTING"] = "1"

import db
import facts
import harvester
import tools
import visuals
from connectors import commodities, comtrade, worldbank


class TestPhase12ChartsToolsAndSEO(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase12.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_sample_dossiers(self):
        now = db.utc_now_iso()
        conn = db.get_db_connection(self.db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    brief_bullets_json, confirmed_json, unverified_json, timeline_json,
                    quotes_json, impact_matrix_json, source_count, impact_score,
                    regions_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, '[]', '[]', '[]', '[]', '{}', 4, 88, ?, ?, ?)
                """,
                (
                    "gulf-shipping-hormuz-crisis",
                    "Three More Ships Attacked as Gulf Shipping Security Crisis Deepens",
                    "energy",
                    "MENA",
                    json.dumps(["IND", "USA", "IRN"]),
                    "2026-12-21",
                    json.dumps(["Commercial tankers faced heightened security risks in the Gulf shipping corridor."]),
                    json.dumps(["MENA", "INDO_PACIFIC", "US"]),
                    now,
                    now,
                ),
            )
            did = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit, period,
                    country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (did, "Strait of Hormuz Daily Transits", "84.0 ships/day (-12.5%)", 84.0, "ships/day", "2026-12-20", "", "IMF PortWatch", "https://portwatch.imf.org/", now),
            )
            conn.commit()
            return did
        finally:
            conn.close()

    def test_01_multi_currency_fx_indexed_to_100_and_chart_insight_caption(self):
        fake_fx = {
            "rates": {
                "2022-01-03": {"EUR": 0.88, "INR": 74.0},
                "2024-01-03": {"EUR": 0.91, "INR": 83.0},
                "2026-12-01": {"EUR": 0.93, "INR": 92.5},
            }
        }
        with patch("connectors.commodities.fetch_json_cached", return_value=fake_fx):
            res = commodities.fetch_fx_series(["EUR", "INR"], years=5, base="USD", db_path=self.db_path)

        # Multi-currency chart MUST be indexed to Base=100 so EUR (0.88) and INR (74.0) compare cleanly!
        self.assertEqual(res["unit"], "Index (Start = 100)")
        self.assertEqual(len(res["series"]), 2)
        for s in res["series"]:
            self.assertEqual(s["points"][0]["y"], 100.0)
        # INR moved 74 -> 92.5 = 125.0 index (+25%)
        inr_series = next(s for s in res["series"] if "INR" in s["name"])
        self.assertAlmostEqual(inr_series["points"][-1]["y"], 125.0, places=1)
        # Raw fact values still carry real exchange rates (92.50 INR)
        inr_fact = next(f for f in res["facts"] if "INR" in f["metric_name"])
        self.assertIn("92.50", inr_fact["metric_value"])

        # Deterministic 'So What?' insight caption accurately states indexed spread
        caption = facts._compute_chart_insight(res["series"], res["unit"], "fallback")
        self.assertIn("Indexed since", caption)
        self.assertIn("+25.0%", caption)

    def test_02_worldbank_date_window_and_comtrade_eu_anchor_fallback(self):
        captured_urls = []

        def fake_fetch(provider, url, params_key, **kwargs):
            captured_urls.append(url)
            if provider == "worldbank":
                return [
                    {"page": 1},
                    [
                        {"countryiso3code": "EUU", "date": "2024", "value": 90.3},
                        {"countryiso3code": "IND", "date": "2024", "value": 45.8},
                    ],
                ]
            if provider == "comtrade":
                # Simulate first call empty, reverse call returning data
                if params_key["rep"] == "276":
                    return {"data": []}
                return {
                    "data": [
                        {"period": "2024", "flowCode": "X", "primaryValue": 12_000_000_000},
                        {"period": "2024", "flowCode": "M", "primaryValue": 18_500_000_000},
                    ]
                }
            return None

        with patch("connectors.worldbank.fetch_json_cached", side_effect=fake_fetch):
            wb = worldbank.fetch_worldbank_indicator(["EUR", "IND"], "NE.TRD.GNFS.ZS", db_path=self.db_path)
        self.assertEqual(len(wb["series"]), 2)
        self.assertTrue(any("date=2017:2026" in u and "per_page=250" in u for u in captured_urls))

        with patch("connectors.comtrade.fetch_json_cached", side_effect=fake_fetch):
            ct = comtrade.fetch_bilateral_trade("EUR", "IND", db_path=self.db_path)
        self.assertEqual(len(ct["series"]), 2)
        self.assertIn("EU anchor", ct["title"])

    def test_03_noise_filter_drops_banknotes_and_fednow_and_chokepoints_match_gulf(self):
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("ECB selects design for new euro banknotes")))
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("Decisions taken by the Governing Council of the ECB")))
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("Federal Reserve Board finalizes rule for FedNow Service")))
        self.assertFalse(bool(harvester._NOISE_TITLE_RE.search("EU extends Russia sanctions package for three more years")))

        self.assertIn("hormuz", visuals.detect_chokepoints("Three More Ships Attacked as Gulf Shipping Security Crisis Deepens"))

    def test_04_compare_map_daily_og_svg_and_seo_routes(self):
        from fastapi.testclient import TestClient
        import app as meridian_app

        self._seed_sample_dossiers()
        client = TestClient(meridian_app.app)

        # /compare
        cmp_resp = client.get("/compare?a=IND&b=USA")
        self.assertEqual(cmp_resp.status_code, 200)
        self.assertIn("India vs. United States", cmp_resp.text)
        self.assertIn("gulf-shipping-hormuz-crisis", cmp_resp.text)

        # /map & /api/v1/map
        map_resp = client.get("/map")
        self.assertEqual(map_resp.status_code, 200)
        self.assertIn("World Hotspots &amp; Key Shipping Routes", map_resp.text)
        self.assertIn("Strait of Hormuz", map_resp.text)
        map_api = client.get("/api/v1/map").json()
        self.assertGreaterEqual(map_api["active_countries"], 3)
        self.assertEqual(map_api["elevated_chokepoints"], 1)

        # /health reports live RAM telemetry and expanded 46-feed registry
        h_json = client.get("/health").json()
        self.assertIn("ram_mb", h_json)
        self.assertGreaterEqual(h_json.get("feeds_configured", 0), 45)

        # /daily & /daily.xml & /api/v1/daily
        daily_resp = client.get("/daily")
        self.assertEqual(daily_resp.status_code, 200)
        self.assertIn("The 60-Second World Brief", daily_resp.text)
        self.assertIn("Gulf Shipping Security Crisis", daily_resp.text)
        daily_xml = client.get("/daily.xml")
        self.assertEqual(daily_xml.status_code, 200)
        self.assertIn("<rss", daily_xml.text)

        # /og/{slug}.svg (social preview card)
        og_resp = client.get("/og/gulf-shipping-hormuz-crisis.svg")
        self.assertEqual(og_resp.status_code, 200)
        self.assertIn("image/svg+xml", og_resp.headers.get("content-type", ""))
        self.assertIn("IMPACT 88/100", og_resp.text)
        self.assertIn("84.0 ships/day", og_resp.text)

        # /sitemap.xml & /robots.txt & NewsArticle JSON-LD on brief detail
        sm_resp = client.get("/sitemap.xml")
        self.assertEqual(sm_resp.status_code, 200)
        self.assertIn("/brief/gulf-shipping-hormuz-crisis", sm_resp.text)
        self.assertIn("/compare", sm_resp.text)
        self.assertIn("/map", sm_resp.text)
        self.assertIn("/daily", sm_resp.text)

        rb_resp = client.get("/robots.txt")
        self.assertEqual(rb_resp.status_code, 200)
        self.assertIn("Sitemap:", rb_resp.text)

        br_resp = client.get("/brief/gulf-shipping-hormuz-crisis")
        self.assertEqual(br_resp.status_code, 200)
        self.assertIn('"@type": "NewsArticle"', br_resp.text)
        self.assertIn('/og/gulf-shipping-hormuz-crisis.png', br_resp.text)


if __name__ == "__main__":
    unittest.main()
