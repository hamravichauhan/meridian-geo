"""
Phase 7 Unit Tests — Gated Dynamic Cross-Verification (Google News RSS,
US Federal Register JSON API, ExtrovertNerd Search), 3-Gate Relevance Filter,
Divergent Official Claims Detection, BIS Policy Rates, and Verification Receipt Strip UI.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as app_mod
import crossverify
import db
from connectors.bis import parse_bis_policy_csv


class TestPhase7CrossVerifyAndBIS(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p7_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p7.db")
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

    def test_01_bis_policy_rates_csv_parser(self):
        sample_csv = (
            "FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\n"
            "M,US,2026-10,4.50\n"
            "M,US,2026-11,4.25\n"
            "M,IN,2026-11,6.25\n"
            "M,XM,2026-11,3.15\n"
        )
        parsed = parse_bis_policy_csv(sample_csv, months=12)
        self.assertEqual(parsed["USA"][-1], {"x": "2026-11", "y": 4.25})
        self.assertEqual(parsed["IND"][-1], {"x": "2026-11", "y": 6.25})
        self.assertEqual(parsed["EUR"][-1], {"x": "2026-11", "y": 3.15})

    def test_02_gated_cross_verification_and_divergent_claims(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, created_at, updated_at)
                VALUES ('us-china-chip-tariffs-2026', 'US Imposes New Semiconductor Export Controls and Tariffs on China', 'trade', 'US', '["CHN","USA"]', '2026-12-21', 'active', 65, ?, ?)
                """,
                (now, now),
            )
            did = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO articles (id, title, summary, body_excerpt, url, source_name, source_tier, region, pillar, countries_json, published_at, first_seen_at, title_norm, content_hash, dossier_id)
                VALUES ('base1', 'US Imposes New Semiconductor Export Controls and Tariffs on China', 'Washington announced new chip export restrictions.', 'Washington announced new chip export restrictions.', 'https://bbc.co.uk/chip1', 'BBC World', 2, 'GLOBAL', 'trade', '["CHN","USA"]', ?, ?, 'us imposes new semiconductor export controls and tariffs on china', 'h1', ?)
                """,
                (now, now, did),
            )
            conn.commit()
        finally:
            conn.close()

        gnews_mock = [
            # On-topic + divergent claim -> MUST PASS 3-gate filter
            {
                "id": "gn1",
                "title": "Beijing Rejects US Semiconductor Export Controls and Tariff Measures as Unlawful",
                "summary": "China commerce ministry strongly rejects new US chip export controls and tariffs.",
                "body_excerpt": "China commerce ministry strongly rejects new US chip export controls and tariffs.",
                "url": "https://scmp.com/beijing-rejects-chip-tariffs",
                "source_name": "SCMP",
                "source_tier": 2,
                "region": "INDO_PACIFIC",
                "pillar": "trade",
                "countries": ["CHN", "USA"],
                "published_at": "2026-12-21T12:00:00+00:00",
                "title_norm": "beijing rejects us semiconductor export controls and tariff measures as unlawful",
                "content_hash": "gnh1",
            },
            # Off-topic noise -> MUST BE REJECTED by 3-gate filter
            {
                "id": "gn_noise",
                "title": "Local Football Championship Finals Draw Record Crowd in Brazil",
                "summary": "Stadium attendance broke records in Rio.",
                "body_excerpt": "Stadium attendance broke records in Rio.",
                "url": "https://sports.example.org/football",
                "source_name": "Sports Wire",
                "source_tier": 2,
                "region": "AMERICAS",
                "pillar": "trade",
                "countries": ["BRA"],
                "published_at": "2026-12-21T12:00:00+00:00",
                "title_norm": "local football championship finals draw record crowd in brazil",
                "content_hash": "gnh2",
            },
        ]
        fedreg_mock = [
            {
                "id": "fr1",
                "title": "Implementation of Additional Semiconductor Export Controls and Tariff Rules for China",
                "summary": "Bureau of Industry and Security updates export control rules on advanced semiconductors for China.",
                "body_excerpt": "Bureau of Industry and Security updates export control rules on advanced semiconductors.",
                "url": "https://www.federalregister.gov/documents/2026/12/21/bis-chip-rule",
                "source_name": "US Federal Register",
                "source_tier": 1,
                "region": "US",
                "pillar": "trade",
                "countries": ["CHN", "USA"],
                "published_at": "2026-12-21T00:00:00+00:00",
                "title_norm": "implementation of additional semiconductor export controls and tariff rules for china",
                "content_hash": "frh1",
            }
        ]

        with patch("crossverify.fetch_google_news_candidates", return_value=gnews_mock), \
             patch("crossverify.fetch_federal_register_candidates", return_value=fedreg_mock), \
             patch("crossverify.fetch_extrovertnerd_search_candidates", return_value=[]):
            res = crossverify.cross_verify_dossier(did, db_path=self.db_path)

        self.assertEqual(res["status"], "ok")
        # 2 on-topic accepted (SCMP + Federal Register), 1 off-topic rejected!
        self.assertEqual(res["added_sources"], 2)
        self.assertEqual(res["divergent_count"], 1)
        self.assertGreaterEqual(res["impact_score"], 80)

        # Verify clean editorial provenance & Divergent Claims render on /brief/{slug}
        detail = self.client.get("/brief/us-china-chip-tariffs-2026")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("official release", detail.text)
        self.assertIn("Divergent Official Claims", detail.text)
        self.assertIn("Beijing Rejects US Semiconductor Export Controls", detail.text)


if __name__ == "__main__":
    unittest.main()
