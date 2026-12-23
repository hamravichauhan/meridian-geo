"""
Phase 29 Unit Tests — 50 Verified Feeds, Live Daily Macro Pulse Cache,
1-Click Share Menu & PNG Card Download, PWA Manifest, and Monetization Trust Pages.
"""

import json
import os
import tempfile
import unittest

from fastapi.testclient import TestClient

os.environ["MERIDIAN_TESTING"] = "1"

import app as meridian_app
import config as _cfg
import db
import tools
from connectors import cache_set


class TestPhase29GrowthAndTrust(unittest.TestCase):
    def setUp(self):
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p29_")
        self.db_path = os.path.join(self.tmpdir.name, "phase29.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)
        meridian_app.reset_rate_limits()
        self.client = TestClient(meridian_app.app)

    def tearDown(self):
        self.tmpdir.cleanup()
        if self._prev_db is None:
            os.environ.pop("MERIDIAN_DB_PATH", None)
        else:
            os.environ["MERIDIAN_DB_PATH"] = self._prev_db

    def test_01_fifty_verified_feeds_configured(self):
        self.assertEqual(len(_cfg.RSS_FEEDS), 50)
        urls = [str(f["url"]) for f in _cfg.RSS_FEEDS]
        self.assertEqual(len(urls), len(set(urls)), "Duplicate RSS feed URL found")
        names = {str(f["name"]) for f in _cfg.RSS_FEEDS}
        self.assertNotIn("MercoPress", names)
        for added in ("Foreign Affairs", "Atlantic Council", "Crisis Group", "Breaking Defense", "Buenos Aires Herald"):
            self.assertIn(added, names)

    def test_02_live_macro_pulse_reads_from_api_cache_and_renders_home(self):
        cache_set(
            "live_macro_pulse",
            "macro_pulse",
            [
                {"label": "Brent Oil", "value": "$74.50", "delta": "+1.2%", "sub": "Live Daily", "url": "/?pillar=energy"},
                {"label": "Gold", "value": "$2,650", "delta": "-0.3%", "sub": "Live Daily", "url": "/?pillar=energy"},
                {"label": "USD / INR", "value": "₹92.80", "delta": "", "sub": "2026-12-22", "url": "/compare/india-vs-united-states"},
                {"label": "US 10Y", "value": "4.35%", "delta": "", "sub": "Treasury", "url": "/?pillar=sanctions"},
            ],
            "https://api.frankfurter.dev/v1/latest",
            ttl_hours=6,
            db_path=self.db_path,
        )
        tiles = tools.build_world_pulse_bar(db_path=self.db_path)
        self.assertEqual(len(tiles), 4)
        self.assertEqual(tiles[0]["label"], "Brent Oil")
        self.assertEqual(tiles[0]["delta"], "+1.2%")

        # Clear memoized cache and confirm homepage displays live macro bar
        with meridian_app._MEM_CACHE_LOCK:
            meridian_app._MEM_CACHE.clear()
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Brent Oil", home.text)
        self.assertIn("$74.50", home.text)
        self.assertIn("+1.2%", home.text)
        self.assertIn('rel="manifest" href="/manifest.json"', home.text)

    def test_03_trust_pages_pwa_manifest_and_share_menu(self):
        for route, marker in (
            ("/about", "Independent Geopolitical Intelligence"),
            ("/privacy", "Your Privacy on Meridian"),
            ("/contact", "Contact Meridian"),
        ):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200, f"Expected 200 for {route}")
            self.assertIn(marker, r.text)

        man = self.client.get("/manifest.json")
        self.assertEqual(man.status_code, 200)
        m_json = man.json()
        self.assertEqual(m_json["short_name"], "Meridian")
        self.assertEqual(m_json["display"], "standalone")

        ico = self.client.get("/static/icon.svg")
        self.assertEqual(ico.status_code, 200)
        self.assertIn("<svg", ico.text)

        # Seed a brief and confirm 1-click Share Menu & PNG card download render cleanly
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, status, impact_score, created_at, updated_at)
                VALUES ('hormuz-oil-test-2026', 'Strait of Hormuz Oil Transit Update', 'energy', 'MENA', '["IRN","IND"]', '2026-12-23', 'active', 82, ?, ?)
                """,
                (now, now),
            )
            conn.commit()
        finally:
            conn.close()

        brief = self.client.get("/brief/hormuz-oil-test-2026")
        self.assertEqual(brief.status_code, 200)
        self.assertIn("https://wa.me/?text=", brief.text)
        self.assertIn("https://twitter.com/intent/tweet?", brief.text)
        self.assertIn("https://www.linkedin.com/sharing/share-offsite/", brief.text)
        self.assertIn('download="meridian-hormuz-oil-test-2026.png"', brief.text)


if __name__ == "__main__":
    unittest.main()
