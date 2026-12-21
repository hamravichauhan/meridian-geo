"""
Phase 6 Unit Tests — Expanded Multi-Region Base Feeds, Filtered ExtrovertNerd
Tech-Geopolitics Crossover, Deterministic World Impact Scorer (0–100), and
Time-Decayed Homepage Ranking.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as app_mod
import config
import db
import harvester
import impact


class _FakeJsonResp:
    def __init__(self, payload, status_code=200):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class TestPhase6ImpactAndSources(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p6_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p6.db")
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

    def test_01_base_feeds_registry_coverage(self):
        self.assertGreaterEqual(len(config.RSS_FEEDS), 25)
        tier1 = [f for f in config.RSS_FEEDS if int(f["tier"]) == 1]
        self.assertGreaterEqual(len(tier1), 7)
        for fm in config.RSS_FEEDS:
            self.assertTrue(str(fm["url"]).startswith("https://"))

    def test_02_extrovertnerd_geo_filter_keeps_chips_drops_saas(self):
        fake_feed = {
            "version": "https://jsonfeed.org/version/1.1",
            "items": [
                {
                    "title": "US Expands Semiconductor Export Controls on Advanced AI Chips to China",
                    "summary": "Washington tightened chip export bans affecting TSMC and ASML lithography tools.",
                    "url": "https://example.org/chip-export-control",
                    "date_published": "2026-12-21T10:00:00+00:00",
                },
                {
                    "title": "Startup Raises $5M for Note-Taking Calendar App",
                    "summary": "A productivity app added dark mode and keyboard shortcuts for freelancers.",
                    "url": "https://example.org/calendar-app",
                    "date_published": "2026-12-21T11:00:00+00:00",
                },
            ],
        }
        with patch("harvester.safe_http_request", return_value=_FakeJsonResp(fake_feed)):
            matched = harvester.harvest_extrovertnerd_geo()
        self.assertEqual(len(matched), 1)
        self.assertIn("Semiconductor Export Controls", matched[0]["title"])
        self.assertIn("CHN", matched[0]["countries"])
        self.assertIn("USA", matched[0]["countries"])

    def test_03_world_impact_scorer_separates_shock_from_noise(self):
        high_dossier = {
            "title": "Strait of Hormuz Tanker Seizure Triggers Emergency Sanctions and Oil Supply Alert",
            "countries_json": json.dumps(["IRN", "USA", "SAU"]),
            "source_count": 4,
        }
        high_articles = [
            {"title": high_dossier["title"], "summary": "Sanctions and oil tanker blockade in Hormuz.", "source_name": "UN News", "source_tier": 1, "region": "GLOBAL"},
            {"title": "US imposes emergency maritime sanctions", "summary": "OFAC sanctions shipping firms.", "source_name": "Federal Reserve", "source_tier": 1, "region": "US"},
            {"title": "India refiners assess Hormuz crude risk", "summary": "Brent crude risk rises.", "source_name": "The Hindu International", "source_tier": 2, "region": "INDO_PACIFIC"},
            {"title": "EU weighs naval escort", "summary": "European shipping alert.", "source_name": "Deutsche Welle World", "source_tier": 2, "region": "EU"},
        ]
        res_hi = impact.compute_dossier_impact(high_dossier, high_articles)
        self.assertGreaterEqual(res_hi["impact_score"], 85)
        self.assertEqual(res_hi["tier"], "HIGH")
        self.assertGreaterEqual(len(res_hi["regions"]), 3)

        low_dossier = {
            "title": "Local Cultural Festival Opens in Small Town",
            "countries_json": "[]",
            "source_count": 1,
        }
        low_articles = [
            {"title": low_dossier["title"], "summary": "Annual music celebration.", "source_name": "Local Wire", "source_tier": 2, "region": "GLOBAL"},
        ]
        res_lo = impact.compute_dossier_impact(low_dossier, low_articles)
        self.assertLess(res_lo["impact_score"], 25)
        self.assertEqual(res_lo["tier"], "LOW")

    def test_04_time_decayed_impact_ranking_on_home(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            # Stale 10-day-old high-impact brief
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, event_date, status, impact_score, created_at, updated_at)
                VALUES ('stale-brief', 'Stale 10-Day-Old Brief', 'trade', '2026-12-10', 'active', 82, '2026-12-10T00:00:00+00:00', '2026-12-10T00:00:00+00:00')
                """
            )
            # Fresh breaking high-impact brief
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, event_date, status, impact_score, created_at, updated_at)
                VALUES ('fresh-shock', 'Fresh Breaking Tariff Shock', 'trade', '2026-12-21', 'active', 78, ?, ?)
                """,
                (now, now),
            )
            conn.commit()
        finally:
            conn.close()

        items = self.client.get("/api/v1/dossiers").json()["dossiers"]
        self.assertEqual(items[0]["slug"], "fresh-shock")
        home_html = self.client.get("/").text
        self.assertIn("IMPACT 78/100", home_html)


if __name__ == "__main__":
    unittest.main()
