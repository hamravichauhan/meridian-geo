"""
Phase 10 Unit & Integration Tests — Story-Adaptive Visual Representation Engine
(Topic-Matched Chart #1, Event-Specific Number Callouts, Zero Forced Charts) +
All 5 Navigation & UX Upgrades (World->Region->Country Flow, Focus Lens,
Breadcrumbs, Lateral Country Switcher, Executive-Top Brief Order & Pivot Links).
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as app_mod
import db
import facts
import visuals


class TestPhase10AdaptiveVisualsAndNav(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p10_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p10.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)
        self.client = TestClient(app_mod.app)

    def tearDown(self):
        self.tmpdir.cleanup()
        if self._prev_testing is None:
            os.environ.pop("MERIDIAN_TESTING", None)
        else:
            os.environ["MERIDIAN_TESTING"] = self._prev_testing
        if self._prev_db is None:
            os.environ.pop("MERIDIAN_DB_PATH", None)
        else:
            os.environ["MERIDIAN_DB_PATH"] = self._prev_db
        if self._prev_disable is None:
            os.environ.pop("MERIDIAN_DISABLE_WORKER", None)
        else:
            os.environ["MERIDIAN_DISABLE_WORKER"] = self._prev_disable

    def test_01_story_adaptive_topic_detection_and_zero_forced_charts(self):
        self.assertEqual(visuals.detect_story_topics("Europe LNG Storage Falls as Natural Gas Pipeline Halts", "", "energy")[0], "lng")
        self.assertEqual(visuals.detect_story_topics("Black Sea Wheat Exports Surge Amid Grain Corridor Talks", "", "energy")[0], "wheat")
        self.assertEqual(visuals.detect_story_topics("RBI and Federal Reserve Hold Policy Interest Rates Amid Inflation", "", "sanctions")[0], "rates_inflation")
        self.assertEqual(visuals.detect_story_topics("India and Japan Sign Joint Naval Defense Pact", "", "defense")[0], "defense_military")
        self.assertEqual(visuals.detect_story_topics("Leaders Hold Annual Diplomatic Summit Meeting", "", "defense")[0], "pure_diplomacy")

        # Pure diplomatic brief with 1 country must NOT get forced irrelevant charts
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, countries_json, event_date, created_at, updated_at)
                VALUES ('dip-summit', 'Leaders Hold Annual Diplomatic Summit Meeting', 'defense', '["IND"]', '2026-12-21', ?, ?)
                """,
                (now, now),
            )
            did = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()

        res = facts.enrich_dossier_facts_and_charts(did, db_path=self.db_path)
        self.assertEqual(res["charts_written"], 0)

    def test_02_verbatim_event_specific_number_callouts(self):
        arts = [
            {
                "title": "EU Adopts 22nd Sanctions Package Extending Measures for 3 Years",
                "summary": "The new package targets 45 vessels and $3.2 billion in oil revenues with a 25% surcharge.",
                "source_name": "EU Council Press",
                "source_tier": 1,
                "url": "https://consilium.europa.eu/news/1",
                "published_at": "2026-12-21T00:00:00+00:00",
            }
        ]
        nums = visuals.extract_story_number_callouts(arts, max_items=4)
        vals = [n["value"].lower() for n in nums]
        self.assertGreaterEqual(len(nums), 3)
        self.assertTrue(any("22nd" in v for v in vals))
        self.assertTrue(any("3 years" in v for v in vals))
        self.assertTrue(any("45 vessels" in v or "$3.2 billion" in v or "25%" in v for v in vals))

    def test_03_all_five_navigation_and_ux_upgrades(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            # Seed 2 India-US trade briefs so a Story Arc forms, plus 1 EU brief
            c1 = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    impact_score, source_count, brief_bullets_json, impact_matrix_json, created_at, updated_at
                ) VALUES ('ind-usa-chip-1', 'US and India Review 25% Semiconductor Tariff Schedule', 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-21', 'active', 86, 4, '["25% tariff review underway."]', '{"immediate":["0-30 days: Customs."],"medium_term":["3-12 months: Flows."],"structural":["1-5 years: Fabs."],"watch_triggers":[]}', ?, ?)
                """,
                (now, now),
            )
            did1 = int(c1.lastrowid)
            conn.execute(
                """
                INSERT INTO articles (id, title, summary, body_excerpt, url, source_name, source_tier, region, pillar, countries_json, published_at, first_seen_at, title_norm, content_hash, dossier_id)
                VALUES ('a10_1', 'US and India Review 25% Semiconductor Tariff Schedule', 'Proposed duties target $4.5 billion in chip components.', 'Proposed duties target $4.5 billion.', 'https://wto.org/news/10', 'WTO News', 1, 'INDO_PACIFIC', 'trade', '["IND","USA"]', ?, ?, 'us and india review 25 semiconductor tariff schedule', 'h10', ?)
                """,
                (now, now, did1),
            )
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, source_count, created_at, updated_at)
                VALUES ('ind-usa-chip-2', 'India Proposes Bilateral Chip Tariff Exemption With US', 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-19', 'active', 75, 2, ?, ?)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, source_count, created_at, updated_at)
                VALUES ('eu-lng-1', 'EU LNG Storage Declines', 'energy', 'EU', '["EUR"]', '2026-12-21', 'active', 70, 2, ?, ?)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO dossier_facts (dossier_id, metric_name, metric_value, raw_value, unit, period, country_iso3, dataset_name, source_url, fetched_at)
                VALUES (?, 'India-US Bilateral Goods Trade', '$118.2B', 118200000000, 'USD', '2024', 'IND', 'UN Comtrade', 'https://comtradeplus.un.org/', ?)
                """,
                (did1, now),
            )
            conn.execute(
                """
                INSERT INTO dossier_charts (dossier_id, chart_key, title, subtitle, chart_type, unit, event_date, series_json, dataset_name, source_url, updated_at)
                VALUES (?, 'bilateral_trade', 'India-US Bilateral Trade', 'Official annual trade', 'bar', 'USD Billions', '2026-12-21', '[{"name":"Exports","points":[{"x":"2024","y":78.0}]}]', 'UN Comtrade', 'https://comtradeplus.un.org/', ?)
                """,
                (did1, now),
            )
            conn.commit()
        finally:
            conn.close()

        # Upgrade #1 & #2: Homepage World->Region->Country->Topic flow + Focus Lens
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("FOCUS:", home.text)
        self.assertIn("Moving the World Today", home.text)
        self.assertIn("All Countries", home.text)
        self.assertIn("Browse by Topic", home.text)
        self.assertNotIn("Track Pages", home.text)

        ind_focus = self.client.get("/?focus=IND")
        self.assertEqual(ind_focus.status_code, 200)
        self.assertIn("Top India Impact Brief", ind_focus.text)
        self.assertIn("ind-usa-chip-1", ind_focus.text)
        self.assertNotIn("eu-lng-1", ind_focus.text)

        # Upgrade #3 & #4: Country Hub Breadcrumbs + Lateral Country Quick-Switcher
        chub = self.client.get("/country/IND")
        self.assertEqual(chub.status_code, 200)
        self.assertIn('aria-label="Breadcrumb"', chub.text)
        self.assertIn('id="countryQuickSwitch"', chub.text)

        # Upgrade #5: Brief Detail Breadcrumbs, Pivot Links, Story Numbers & Executive-Top Order
        detail = self.client.get("/brief/ind-usa-chip-1")
        self.assertEqual(detail.status_code, 200)
        txt = detail.text
        self.assertIn('aria-label="Breadcrumb"', txt)
        self.assertIn('id="navProgressBar"', txt)
        self.assertIn("speculationrules", txt)
        self.assertIn("India Exposure", txt)
        self.assertIn("Key Figures in This Event", txt)
        self.assertIn("25%", txt)
        # Executive Top (Visual Data + What Happens Next) must appear BEFORE Analyst Proof (Verified Numbers)
        self.assertLess(txt.index("Visual Data &amp; Context"), txt.index("All Verified Numbers &amp; Data Sources"))
        self.assertLess(txt.index("What Happens Next"), txt.index("All Verified Numbers &amp; Data Sources"))


if __name__ == "__main__":
    unittest.main()
