"""
Phase 4 Unit & Integration Tests — FastAPI + Jinja2 Editorial Frontend,
Theme-Synced Slim ECharts + CSV/Embed, SSRF-Safe Live URL Diff Watcher,
Global Deduplication, XSS Escaping, and Subscriber Privacy (Guardrail #2).
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import app as app_mod
import db
import watcher


class _FakeHtmlResp:
    def __init__(self, status_code=200, html_text=""):
        self.status_code = status_code
        self.content = html_text.encode("utf-8")
        self.text = html_text
        self.headers = {"Content-Type": "text/html"}


class TestPhase4UIAndWatcher(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p4_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p4.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)
        app_mod.reset_rate_limits()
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

    def _seed_full_dossier(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    brief_bullets_json, confirmed_json, unverified_json,
                    timeline_json, quotes_json, impact_matrix_json,
                    synthesis_mode, verification_status, source_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, 'deterministic', 'verified', 3, ?, ?)
                """,
                (
                    "us-india-tariff-2026-12-21",
                    "US-India Semiconductor Tariff Review <script>alert(1)</script>",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND", "USA"]),
                    "2026-12-21",
                    json.dumps(["Bilateral trade totaled $118.2B in 2024.", "WTO opened formal consultations."]),
                    json.dumps(["[WTO News] Formal tariff review notice published."]),
                    json.dumps(["[Developing · Single source: Wire] Sector exemptions under discussion."]),
                    json.dumps([{"date": "2026-12-21", "source": "WTO News", "source_tier": 1, "headline": "WTO Notice", "url": "https://www.wto.org/news/1"}]),
                    json.dumps([{"quote": "Bilateral tariff stability is essential for resilient supply chains.", "speaker": "WTO Official", "source": "WTO News", "date": "2026-12-21", "url": "https://www.wto.org/news/1"}]),
                    json.dumps({
                        "immediate": ["0-30 days: Customs review."],
                        "medium_term": ["3-12 months: Exposure centers on $118.2B bilateral trade."],
                        "structural": ["1-5 years: Indo-Pacific supply chain realignment."],
                        "watch_triggers": [{"date": "2027-01-15", "event": "Comment deadline", "url": "https://www.wto.org/news/1"}],
                    }),
                    now,
                    now,
                ),
            )
            did = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit,
                    period, country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, 'India-US Bilateral Goods Trade', '$118.2B', 118200000000, 'USD', '2024', 'IND', 'UN Comtrade', 'https://comtradeplus.un.org/', ?)
                """,
                (did, now),
            )
            c_cur = conn.execute(
                """
                INSERT INTO dossier_charts (
                    dossier_id, chart_key, title, subtitle, chart_type, unit,
                    event_date, series_json, dataset_name, source_url, updated_at
                ) VALUES (?, 'bilateral_trade', 'India-US Bilateral Trade', 'Annual goods trade', 'bar', 'USD Billions', '2026-12-21', ?, 'UN Comtrade', 'https://comtradeplus.un.org/', ?)
                """,
                (
                    did,
                    json.dumps([{"name": "Exports", "points": [{"x": "2023", "y": 75.0}, {"x": "2024", "y": 78.0}]}]),
                    now,
                ),
            )
            cid = int(c_cur.lastrowid)
            conn.commit()
            return did, cid
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Non-blocking /health + Security Headers
    # ------------------------------------------------------------------
    def test_01_health_and_security_headers(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["service"], "meridian")
        self.assertIn("Content-Security-Policy", r.headers)
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")

    # ------------------------------------------------------------------
    # 2. Home Feed, XSS Escaping, Slim Deferred ECharts & Detail Brief
    # ------------------------------------------------------------------
    def test_02_home_and_dossier_detail_xss_and_charts(self):
        _did, cid = self._seed_full_dossier()

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("/static/tokens.css", home.text)
        self.assertIn('/static/echarts.common.min.js" defer', home.text)
        # Hostile script tag in title MUST be auto-escaped
        self.assertNotIn("<script>alert(1)</script>", home.text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", home.text)

        detail = self.client.get("/brief/us-india-tariff-2026-12-21")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("Auditable Fact &amp; Number Sheet", detail.text)
        self.assertIn("data-label=\"Metric\"", detail.text)
        self.assertIn("$118.2B", detail.text)
        self.assertIn("Data-Grounded Future Impact Matrix", detail.text)
        self.assertIn("Bilateral tariff stability is essential", detail.text)

        # 1-click CSV download
        csv_res = self.client.get(f"/api/v1/charts/{cid}.csv")
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("text/csv", csv_res.headers.get("content-type", ""))
        self.assertIn("period,Exports", csv_res.text)
        self.assertIn("2024,78.0", csv_res.text)

        # 1-click iframe embed allows frame-ancestors *
        emb = self.client.get(f"/embed/chart/{cid}")
        self.assertEqual(emb.status_code, 200)
        self.assertIn("frame-ancestors *", emb.headers.get("Content-Security-Policy", ""))

    # ------------------------------------------------------------------
    # 3. URL Watcher: Global Deduplication, Diffing, SSRF & Privacy Guardrail #2
    # ------------------------------------------------------------------
    def test_03_url_watcher_dedupe_diff_ssrf_and_privacy(self):
        secret_tg = "9988776655"
        secret_email = "analyst-secret-private@example.org"
        target_url = "https://ustr.gov/tariff-notice-2026"

        # Mock DNS to public IP for ustr.gov
        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            r1 = self.client.post(
                "/api/v1/watcher/subscribe",
                json={"url": target_url, "label": "USTR Notice", "channel": "telegram", "destination": secret_tg},
            )
            self.assertEqual(r1.status_code, 201)
            d1 = r1.json()
            self.assertFalse(d1["deduplicated"])
            self.assertEqual(d1["watcher_count"], 1)
            self.assertNotIn(secret_tg, r1.text)

            # Second subscriber watches exact same URL -> globally deduplicated!
            r2 = self.client.post(
                "/api/v1/watcher/subscribe",
                json={"url": target_url + "?utm_source=test", "label": "USTR Notice", "channel": "email", "destination": secret_email},
            )
            self.assertEqual(r2.status_code, 201)
            d2 = r2.json()
            self.assertTrue(d2["deduplicated"])
            self.assertEqual(d2["watcher_count"], 2)
            self.assertEqual(d2["watched_url_id"], d1["watched_url_id"])
            self.assertNotIn(secret_email, r2.text)

            # Verify only 1 row exists in watched_urls
            conn = db.get_db_connection(self.db_path)
            try:
                cnt = int(conn.execute("SELECT COUNT(*) FROM watched_urls").fetchone()[0])
                self.assertEqual(cnt, 1)
            finally:
                conn.close()

            # Simulate baseline fetch then updated fetch -> clean unified diff
            wid = d1["watched_url_id"]
            with patch("watcher.safe_http_request", return_value=_FakeHtmlResp(200, "<html><body><p>Effective date: January 1, 2027</p><p>Tariff rate: 15%</p></body></html>")):
                chk1 = watcher.check_watched_url(wid, db_path=self.db_path)
                self.assertFalse(chk1["changed"])

            with patch("watcher.safe_http_request", return_value=_FakeHtmlResp(200, "<html><body><p>Effective date: February 15, 2027</p><p>Tariff rate: 18%</p></body></html>")):
                chk2 = watcher.check_watched_url(wid, db_path=self.db_path)
                self.assertTrue(chk2["changed"])
                self.assertIn("-Effective date: January 1, 2027", chk2["diff_unified"])
                self.assertIn("+Effective date: February 15, 2027", chk2["diff_unified"])

        # Guardrail #2 Privacy Check: public HTML & JSON watcher endpoints MUST NEVER leak destinations
        pub_html = self.client.get("/watcher")
        self.assertEqual(pub_html.status_code, 200)
        self.assertIn("February 15, 2027", pub_html.text)
        self.assertNotIn(secret_tg, pub_html.text)
        self.assertNotIn(secret_email, pub_html.text)

        pub_json = self.client.get("/api/v1/watcher")
        self.assertEqual(pub_json.status_code, 200)
        self.assertNotIn(secret_tg, pub_json.text)
        self.assertNotIn(secret_email, pub_json.text)

        # SSRF attempt on Watcher POST must return 400
        ssrf_res = self.client.post(
            "/api/v1/watcher/subscribe",
            json={"url": "http://169.254.169.254/latest/meta-data/", "channel": "web"},
        )
        self.assertEqual(ssrf_res.status_code, 400)

    # ------------------------------------------------------------------
    # 4. Per-User Free Watch Limit Enforcement (Max 5)
    # ------------------------------------------------------------------
    def test_04_per_user_watch_limit(self):
        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            for i in range(5):
                res = watcher.register_watch(
                    f"https://example.org/notice-{i}",
                    "user-limit-test@example.com",
                    channel="web",
                    db_path=self.db_path,
                )
                self.assertEqual(res["status"], "ok")

            with self.assertRaises(ValueError) as ctx:
                watcher.register_watch(
                    "https://example.org/notice-6",
                    "user-limit-test@example.com",
                    channel="web",
                    db_path=self.db_path,
                )
            self.assertIn("Free limit reached", str(ctx.exception))

    # ------------------------------------------------------------------
    # 5. Enriched-First Ranking, RSS/JSON Feeds, Pillar Polish & Default Watches
    # ------------------------------------------------------------------
    def test_05_enriched_ranking_feeds_and_default_watches(self):
        import harvester

        # Defense phrase classification check
        self.assertEqual(
            harvester.classify_pillar("India, Egypt explore joint defence production and supply chain integration"),
            "defense",
        )

        # Insert an unenriched newer dossier + an enriched older dossier -> enriched must rank #1
        self._seed_full_dossier()
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, event_date, status, created_at, updated_at)
                VALUES ('unenriched-newer', 'Unenriched Newer Wire', 'trade', '2026-12-22', 'active', ?, ?)
                """,
                (now, now),
            )
            conn.commit()
        finally:
            conn.close()

        api_list = self.client.get("/api/v1/dossiers").json()["dossiers"]
        self.assertEqual(api_list[0]["slug"], "us-india-tariff-2026-12-21")

        rss = self.client.get("/rss.xml")
        self.assertEqual(rss.status_code, 200)
        self.assertIn("application/rss+xml", rss.headers.get("content-type", ""))
        self.assertIn("us-india-tariff-2026-12-21", rss.text)

        jf = self.client.get("/feed.json")
        self.assertEqual(jf.status_code, 200)
        self.assertEqual(jf.json()["version"], "https://jsonfeed.org/version/1.1")
        self.assertGreaterEqual(len(jf.json()["items"]), 2)

        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            seeded = watcher.seed_default_watches(db_path=self.db_path)
            self.assertEqual(seeded, len(watcher.DEFAULT_OFFICIAL_WATCHES))
            # Idempotent on second call
            self.assertEqual(watcher.seed_default_watches(db_path=self.db_path), 0)


if __name__ == "__main__":
    unittest.main()
