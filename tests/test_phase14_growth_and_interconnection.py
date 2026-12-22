"""
Meridian — Phase 16 Tests (Engagement, Instant Completeness & SEO/Viral Growth):
  - Real 1200x630 PNG OpenGraph cards (`/og/{slug}.png`) for WhatsApp / X / LinkedIn / Telegram
  - Clean SEO compare URLs (`/compare/india-vs-united-states`) + 404 on invalid pairs
  - Programmatic SEO `/sitemap.xml` (30 compare pairs + 30 country hubs + active briefs)
  - Zero-dead-end interconnection on `/brief/{slug}` (Connected Stories, Next Big Story,
    inline bilateral Compare promo, Copy X / LinkedIn Post, Share Scenario)
  - 1-click Compare & World Map buttons on `/country/{iso3}`
  - Worker expanded parallel enrichment capacities & silent on-visit auto-enrichment helper
"""

import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

os.environ["MERIDIAN_TESTING"] = "1"

import app as meridian_app
import db
import tools
import worker as worker_mod


class TestPhase16GrowthAndInterconnection(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase16.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_dossiers(self):
        now = db.utc_now_iso()
        conn = db.get_db_connection(self.db_path)
        try:
            dossiers = [
                (
                    "us-india-tariff-talks-2026",
                    "United States and India Open Bilateral Tariff Reduction Talks",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND", "USA"]),
                    "2026-12-22",
                    86,
                    5,
                ),
                (
                    "india-eu-trade-corridor",
                    "India and European Union Expand Maritime Trade Corridor",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND", "EUR"]),
                    "2026-12-21",
                    74,
                    4,
                ),
                (
                    "us-china-semiconductor-export-rules",
                    "US Tightens Semiconductor Export Controls Targeting China",
                    "trade",
                    "US",
                    json.dumps(["USA", "CHN"]),
                    "2026-12-20",
                    91,
                    6,
                ),
                (
                    "hormuz-oil-tanker-shipping-risk",
                    "Strait of Hormuz Oil Tanker Rerouting Raises Brent Crude Premium",
                    "energy",
                    "MENA",
                    json.dumps(["IRN", "IND"]),
                    "2026-12-19",
                    82,
                    3,
                ),
            ]
            ids = []
            for slug, title, pillar, region, countries_json, ev_date, imp, src_cnt in dossiers:
                cur = conn.execute(
                    """
                    INSERT INTO dossiers (
                        slug, title, pillar, region, countries_json, event_date, status,
                        brief_bullets_json, confirmed_json, unverified_json, timeline_json,
                        quotes_json, impact_matrix_json, source_count, impact_score,
                        regions_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, '[]', '[]', '[]', '[]', '{}', ?, ?, '["INDO_PACIFIC"]', ?, ?)
                    """,
                    (
                        slug,
                        title,
                        pillar,
                        region,
                        countries_json,
                        ev_date,
                        json.dumps([f"Verified summary bullet for {title}."]),
                        src_cnt,
                        imp,
                        now,
                        now,
                    ),
                )
                ids.append(int(cur.lastrowid))

            # Add one verified fact to the primary brief for PNG metric banner + shock calculator
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit, period,
                    country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ids[0],
                    "India <-> United States Total Goods Trade",
                    "$117.9B",
                    117900000000.0,
                    "USD",
                    "2023",
                    "IND",
                    "World Bank WITS",
                    "https://wits.worldbank.org/",
                    now,
                ),
            )
            conn.commit()
            return ids
        finally:
            conn.close()

    def test_01_og_png_share_card_is_valid_1200x630_png(self):
        from fastapi.testclient import TestClient

        self._seed_dossiers()
        client = TestClient(meridian_app.app)

        resp = client.get("/og/us-india-tariff-talks-2026.png")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("content-type"), "image/png")
        self.assertTrue(resp.content.startswith(b"\x89PNG\r\n\x1a\n"))

        img = Image.open(io.BytesIO(resp.content))
        self.assertEqual(img.size, (1200, 630))

        # Unknown slug returns 404
        self.assertEqual(client.get("/og/does-not-exist-brief.png").status_code, 404)

    def test_02_clean_seo_compare_urls_and_sitemap_coverage(self):
        from fastapi.testclient import TestClient

        self._seed_dossiers()
        client = TestClient(meridian_app.app)

        # Resolve slug helper checks
        self.assertEqual(tools.resolve_compare_slug("india-vs-united-states"), ("IND", "USA"))
        self.assertEqual(tools.resolve_compare_slug("ind-vs-chn"), ("IND", "CHN"))
        self.assertIsNone(tools.resolve_compare_slug("india-vs-india"))
        self.assertIsNone(tools.resolve_compare_slug("atlantis-vs-narnia"))

        # Live clean SEO compare page
        cmp_resp = client.get("/compare/india-vs-united-states")
        self.assertEqual(cmp_resp.status_code, 200)
        self.assertIn("India vs. United States", cmp_resp.text)
        self.assertIn('rel="canonical"', cmp_resp.text)
        self.assertIn("/compare/india-vs-united-states", cmp_resp.text)
        self.assertIn("us-india-tariff-talks-2026", cmp_resp.text)

        # Invalid pair returns 404
        self.assertEqual(client.get("/compare/invalid-vs-country").status_code, 404)

        # Sitemap contains country hubs AND programmatic bilateral compare pairs
        sm = client.get("/sitemap.xml")
        self.assertEqual(sm.status_code, 200)
        self.assertIn("/country/IND", sm.text)
        self.assertIn("/country/USA", sm.text)
        self.assertIn("/compare/india-vs-united-states", sm.text)
        self.assertIn("/compare/india-vs-china", sm.text)
        self.assertIn("/brief/us-india-tariff-talks-2026", sm.text)

    def test_03_brief_zero_dead_ends_and_social_sharing_ui(self):
        from fastapi.testclient import TestClient

        self._seed_dossiers()
        client = TestClient(meridian_app.app)

        resp = client.get("/brief/us-india-tariff-talks-2026")
        self.assertEqual(resp.status_code, 200)
        html = resp.text

        # Real PNG OG image + canonical URL
        self.assertIn("/og/us-india-tariff-talks-2026.png", html)
        self.assertIn('rel="canonical"', html)

        # Social copy & bilateral compare promo
        self.assertIn("Copy X / LinkedIn Post", html)
        self.assertIn("Compare India vs United States", html)
        self.assertIn("/compare/india-vs-united-states", html)

        # Connected stories + Next Big Story
        self.assertIn("Keep Reading &mdash; Connected Stories", html)
        self.assertIn("india-eu-trade-corridor", html)
        self.assertIn("NEXT BIG STORY", html)
        self.assertIn("us-china-semiconductor-export-rules", html)

        # What-If shock calculator has Share Scenario button
        self.assertIn("Share Scenario", html)

    def test_04_country_hub_has_compare_and_world_map_links(self):
        from fastapi.testclient import TestClient

        self._seed_dossiers()
        client = TestClient(meridian_app.app)

        resp = client.get("/country/IND")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("View on World Map", resp.text)
        self.assertIn("/map", resp.text)
        self.assertIn("/compare/india-vs-united-states", resp.text)

    def test_05_worker_caps_and_deduped_bg_enrichment(self):
        ids = self._seed_dossiers()
        did = ids[1]  # has 0 facts and no persisted deep analysis

        with (
            patch("app._facts_mod.enrich_dossier_facts_and_charts") as mock_facts,
            patch("app.deep_analysis.generate_deep_analysis") as mock_deep,
        ):
            meridian_app._bg_enrich_dossier(did, needs_facts=True, needs_deep=True)
            mock_facts.assert_called_once_with(did)
            mock_deep.assert_called_once_with(did, fetch_full_text=True, allow_llm=False)

        # Confirm worker cycle default capacity was raised to 25 for instant completeness
        import inspect

        sig = inspect.signature(worker_mod.MeridianWorker.run_cycle_once)
        self.assertGreaterEqual(sig.parameters["max_dossiers_per_cycle"].default, 25)


if __name__ == "__main__":
    unittest.main()
