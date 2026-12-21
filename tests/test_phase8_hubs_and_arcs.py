"""
Phase 8 Unit Tests — Country Exposure Hubs (/countries, /country/{iso3})
and Multi-Week Developing Story Arcs (/arcs + JSON APIs).
"""

import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

import app as app_mod
import db


class TestPhase8HubsAndArcs(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p8_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p8.db")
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

    def _seed_bilateral_arc(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            c1 = conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, source_count, brief_bullets_json, created_at, updated_at)
                VALUES ('ind-usa-tariff-ch1', 'US and India Open Bilateral Tariff Talks', 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-18', 'active', 72, 3, '["Talks opened on semiconductor duties."]', ?, ?)
                """,
                (now, now),
            )
            did1 = int(c1.lastrowid)
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, source_count, brief_bullets_json, created_at, updated_at)
                VALUES ('ind-usa-tariff-ch2', 'New Delhi Proposes Duty Exemption on Chip Inputs', 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-21', 'active', 81, 4, '["Exemption draft circulated."]', ?, ?)
                """,
                (now, now),
            )
            conn.execute(
                """
                INSERT INTO dossier_facts (dossier_id, metric_name, metric_value, raw_value, unit, period, country_iso3, dataset_name, source_url, fetched_at)
                VALUES (?, 'India Real GDP Growth (%)', '6.5%', 6.5, '%', '2026', 'IND', 'IMF WEO DataMapper', 'https://www.imf.org/', ?)
                """,
                (did1, now),
            )
            conn.commit()
        finally:
            conn.close()

    def test_01_countries_index_and_country_hub(self):
        self._seed_bilateral_arc()

        idx = self.client.get("/countries")
        self.assertEqual(idx.status_code, 200)
        self.assertIn("India", idx.text)
        self.assertIn("/country/IND", idx.text)

        hub = self.client.get("/country/IND")
        self.assertEqual(hub.status_code, 200)
        self.assertIn("India — Geopolitical &amp; Macro Exposure", hub.text)
        self.assertIn("6.5%", hub.text)
        self.assertIn("United States (2)", hub.text)

        # Case-insensitive lowercase works; unknown ISO3 returns 404
        self.assertEqual(self.client.get("/country/usa").status_code, 200)
        self.assertEqual(self.client.get("/country/ZZZ").status_code, 404)

        api_c = self.client.get("/api/v1/countries/IND")
        self.assertEqual(api_c.status_code, 200)
        self.assertEqual(api_c.json()["brief_count"], 2)

    def test_02_story_arcs_page_and_api(self):
        self._seed_bilateral_arc()

        pg = self.client.get("/arcs")
        self.assertEqual(pg.status_code, 200)
        self.assertIn("India – United States: Trade &amp; Tariffs", pg.text)
        self.assertIn("PEAK IMPACT 81/100", pg.text)
        self.assertIn("ind-usa-tariff-ch2", pg.text)

        api_a = self.client.get("/api/v1/arcs")
        self.assertEqual(api_a.status_code, 200)
        arcs = api_a.json()["arcs"]
        self.assertEqual(len(arcs), 1)
        self.assertEqual(arcs[0]["chapter_count"], 2)
        self.assertEqual(arcs[0]["max_impact_score"], 81)


if __name__ == "__main__":
    unittest.main()
