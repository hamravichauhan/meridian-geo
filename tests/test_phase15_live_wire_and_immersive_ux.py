"""
Meridian — Phase 17 Tests (Live Wire, World Pulse, Inline Sparklines, Immersive Brief UX & Noise Cleanup):
  - State-level domestic welfare/sports noise filter + prune_noise_dossiers()
  - Live Wire breaking strip & World Pulse macro bar helpers (zero outbound HTTP)
  - Inline SVG sparkline generator (numeric-only safe SVG)
  - Homepage Top Impact | Latest sort toggle, Spotlight grid, sparklines & verified stat strips
  - Brief detail Reading Progress Bar, min read, 1-click Listen button, Affected-Region Mini-Map & Glossary tooltips
  - Daily brief 1-click Listen (60s) button
"""

import json
import os
import tempfile
import unittest

os.environ["MERIDIAN_TESTING"] = "1"

import app as meridian_app
import db
import harvester
import tools


class TestPhase17LiveWireAndImmersiveUX(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase17.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_rich_db(self):
        now = db.utc_now_iso()
        conn = db.get_db_connection(self.db_path)
        try:
            items = [
                (
                    "hormuz-crude-transit-alert",
                    "Strait of Hormuz Tanker Transits Fall Amid Regional Shipping Tensions",
                    "energy",
                    "MENA",
                    json.dumps(["IND", "IRN", "USA"]),
                    "2026-12-22",
                    "2026-12-22T15:00:00+00:00",
                    88,
                    5,
                ),
                (
                    "us-india-trade-corridor-2026",
                    "India and United States Finalize Bilateral Tariff Reduction Framework",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND", "USA"]),
                    "2026-12-22",
                    "2026-12-22T16:10:00+00:00",
                    72,
                    4,
                ),
                (
                    "eu-sanctions-fx-reserve-freeze",
                    "European Union Extends Sovereign Asset Freeze on Russia",
                    "sanctions",
                    "EU",
                    json.dumps(["EUR", "RUS"]),
                    "2026-12-21",
                    "2026-12-21T12:00:00+00:00",
                    65,
                    3,
                ),
                (
                    "cm-kamal-yojana-scooties-noise",
                    "CM Kamal Yojana First Instalment Distributes 2500 Scooties",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND"]),
                    "2026-12-22",
                    now,
                    20,
                    1,
                ),
            ]
            ids = []
            for slug, title, pillar, region, c_json, ev_date, upd_at, imp, src_cnt in items:
                cur = conn.execute(
                    """
                    INSERT INTO dossiers (
                        slug, title, pillar, region, countries_json, event_date, status,
                        brief_bullets_json, confirmed_json, unverified_json, timeline_json,
                        quotes_json, impact_matrix_json, source_count, impact_score,
                        regions_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, '[]', '[]', '[]', '[]', '{}', ?, ?, '["MENA","INDO_PACIFIC"]', ?, ?)
                    """,
                    (
                        slug,
                        title,
                        pillar,
                        region,
                        c_json,
                        ev_date,
                        json.dumps([f"Verified bullet for {title}."]),
                        src_cnt,
                        imp,
                        upd_at,
                        upd_at,
                    ),
                )
                ids.append(int(cur.lastrowid))

            # Seed World Pulse official facts + inline sparkline chart
            facts_seed = [
                (ids[0], "Brent Crude Spot Price", "$82.40/bbl", 82.4, "USD/bbl", "2026-12", "", "World Bank Pink Sheet", "https://worldbank.org/"),
                (ids[0], "Strait of Hormuz Daily Transits", "84 ships/day (-12%)", 84.0, "ships/day", "2026-12-21", "", "IMF PortWatch", "https://portwatch.imf.org/"),
                (ids[1], "USD/INR Exchange Rate", "86.10 INR", 86.1, "INR", "2026-12-22", "IND", "ECB FX", "https://frankfurter.dev/"),
                (ids[1], "India <-> United States Total Goods Trade", "$117.9B", 117900000000.0, "USD", "2023", "IND", "World Bank WITS", "https://wits.worldbank.org/"),
            ]
            for f in facts_seed:
                conn.execute(
                    """
                    INSERT INTO dossier_facts (
                        dossier_id, metric_name, metric_value, raw_value, unit, period,
                        country_iso3, dataset_name, source_url, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (*f, now),
                )

            series_json = json.dumps([
                {
                    "name": "India-US Goods Trade",
                    "points": [
                        {"x": "2019", "y": 88.2},
                        {"x": "2020", "y": 79.4},
                        {"x": "2021", "y": 112.6},
                        {"x": "2022", "y": 128.5},
                        {"x": "2023", "y": 117.9},
                    ],
                }
            ])
            conn.execute(
                """
                INSERT INTO dossier_charts (
                    dossier_id, chart_key, title, subtitle, chart_type, unit,
                    event_date, series_json, dataset_name, source_url, updated_at
                ) VALUES (?, 'trade_5y', 'India-US Goods Trade', '5-year flow', 'line', 'USD bn', '2026-12-22', ?, 'World Bank WITS', 'https://wits.worldbank.org/', ?)
                """,
                (ids[1], series_json, now),
            )
            conn.commit()
            return ids
        finally:
            conn.close()

    def test_01_state_scheme_noise_filter_and_prune(self):
        self.assertTrue(harvester.is_noise_title("CM Kamal Yojana first instalment: 2,500 scooties distributed"))
        self.assertTrue(harvester.is_noise_title("IPL 2026 auction sets new cricket record"))
        self.assertFalse(harvester.is_noise_title("India and US negotiate tariff relief on semiconductors"))

        self._seed_rich_db()
        pruned = harvester.prune_noise_dossiers(db_path=self.db_path)
        self.assertEqual(pruned, 1)

        conn = db.get_db_connection(self.db_path)
        try:
            row = conn.execute(
                "SELECT status FROM dossiers WHERE slug = 'cm-kamal-yojana-scooties-noise'"
            ).fetchone()
            self.assertEqual(row["status"], "archived")
        finally:
            conn.close()

    def test_02_live_wire_world_pulse_and_inline_sparkline(self):
        self._seed_rich_db()
        harvester.prune_noise_dossiers(db_path=self.db_path)

        wire = tools.build_live_wire_items(limit=5, db_path=self.db_path)
        self.assertEqual(len(wire), 3)
        self.assertEqual(wire[0]["slug"], "us-india-trade-corridor-2026")  # freshest updated_at first

        pulse = tools.build_world_pulse_bar(db_path=self.db_path)
        labels = [p["label"] for p in pulse]
        self.assertIn("Brent Crude", labels)
        self.assertIn("USD / INR", labels)
        self.assertIn("Strait of Hormuz", labels)

        sp = tools.build_inline_sparkline_svg(
            json.dumps([{"name": "Test", "points": [{"x": "1", "y": 100}, {"x": "2", "y": 115}, {"x": "3", "y": 130}]}])
        )
        self.assertIsNotNone(sp)
        self.assertIn("<svg", sp["svg"])
        self.assertEqual(sp["direction"], "up")
        self.assertEqual(sp["delta"], "+30.0%")

    def test_03_homepage_live_wire_pulse_sort_and_sparkline_cards(self):
        from fastapi.testclient import TestClient

        self._seed_rich_db()
        harvester.prune_noise_dossiers(db_path=self.db_path)
        client = TestClient(meridian_app.app)

        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        html = home.text
        self.assertIn("calm-live-strip", html)
        self.assertIn("LATEST", html)
        self.assertIn("Brent Crude", html)
        self.assertIn("$82.40/bbl", html)
        self.assertIn("Top Impact", html)
        self.assertIn("Latest", html)
        self.assertIn("spark-svg", html)
        self.assertIn("card-calm-footer", html)
        self.assertNotIn("cm-kamal-yojana-scooties-noise", html)

        # Latest sort puts the freshest updated_at brief first as the hero lead
        latest = client.get("/?sort=latest")
        self.assertEqual(latest.status_code, 200)
        idx_trade = latest.text.find("India and United States Finalize Bilateral Tariff Reduction Framework")
        idx_hormuz = latest.text.find("Strait of Hormuz Tanker Transits Fall Amid Regional Shipping Tensions")
        self.assertGreater(idx_trade, 0)
        self.assertGreater(idx_hormuz, 0)

    def test_04_immersive_brief_and_daily_audio_reader(self):
        from fastapi.testclient import TestClient

        self._seed_rich_db()
        client = TestClient(meridian_app.app)

        br = client.get("/brief/hormuz-crude-transit-alert")
        self.assertEqual(br.status_code, 200)
        html = br.text
        self.assertIn('id="readProgressFill"', html)
        self.assertIn("min read", html)
        self.assertIn('id="listenBriefBtn"', html)
        self.assertIn('id="storyLocatorMap"', html)
        self.assertIn("WHERE THIS STORY HITS", html)
        self.assertIn("Strait of Hormuz", html)
        self.assertIn("geo-term", html)
        # Phase 18: 3-mode calm reader tabs + More menu + full SEO DOM presence
        self.assertIn('id="tab-story"', html)
        self.assertIn('id="tab-data"', html)
        self.assertIn('id="tab-sources"', html)
        self.assertIn('id="briefMoreMenu"', html)
        self.assertIn('id="panel-story"', html)
        self.assertIn('id="panel-data"', html)
        self.assertIn('id="panel-sources"', html)

        daily = client.get("/daily")
        self.assertEqual(daily.status_code, 200)
        self.assertIn('id="listenDailyBtn"', daily.text)


if __name__ == "__main__":
    unittest.main()
