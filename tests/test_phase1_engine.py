"""
Phase 1 Unit Tests — Core Engine (SQLite WAL + FTS5, Reversible Migrations,
Test DB Guard, SSRF Guard, RSS Harvester + Fuzzy Dedupe, TF-IDF Event Clusterer).
"""

import json
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import clusterer
import config
import db
import harvester
import migrations


class _FakeResponse:
    def __init__(self, status_code=200, headers=None, content=b""):
        self.status_code = status_code
        self.headers = headers or {}
        self._content = content
        self.closed = False

    def close(self):
        self.closed = True


class TestPhase1CoreEngine(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        os.environ["MERIDIAN_TESTING"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p1_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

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

    # ------------------------------------------------------------------
    # 1. Guardrail #4: Loud Test DB Guard
    # ------------------------------------------------------------------
    def test_01_test_db_guard_blocks_production_path(self):
        with self.assertRaises(RuntimeError) as ctx:
            config.assert_test_db_isolated(config.DEFAULT_DB_PATH)
        self.assertIn("TEST DB GUARD TRIPPED", str(ctx.exception))

        with self.assertRaises(RuntimeError):
            db.get_db_connection(config.DEFAULT_DB_PATH)

    # ------------------------------------------------------------------
    # 2. SQLite WAL + FTS5 + Sync Triggers
    # ------------------------------------------------------------------
    def test_02_sqlite_wal_and_fts5_search(self):
        conn = db.get_db_connection(self.db_path)
        try:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
            fk = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
            self.assertEqual(str(mode).lower(), "wal")
            self.assertEqual(int(fk), 1)

            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date,
                    brief_bullets_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "india-us-tariff-review-2026-12-21",
                    "India and United States Initiate Semiconductor Tariff Review",
                    "trade",
                    "INDO_PACIFIC",
                    json.dumps(["IND", "USA"]),
                    "2026-12-21",
                    json.dumps(["Bilateral trade discussions cover semiconductor supply chains."]),
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        hits = db.search_dossiers_fts("semiconductor tariff", db_path=self.db_path)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["slug"], "india-us-tariff-review-2026-12-21")

        # Update title and verify FTS5 trigger stays synced
        conn = db.get_db_connection(self.db_path)
        try:
            conn.execute(
                "UPDATE dossiers SET title = ? WHERE slug = ?",
                ("India and US Announce Maritime LNG Corridor", "india-us-tariff-review-2026-12-21"),
            )
            conn.commit()
        finally:
            conn.close()

        self.assertEqual(len(db.search_dossiers_fts("maritime corridor", db_path=self.db_path)), 1)

    # ------------------------------------------------------------------
    # 3. Reversible Migrations with Pre-Migration Backup
    # ------------------------------------------------------------------
    def test_03_reversible_migrations_up_and_down(self):
        res_up = migrations.up(self.db_path, create_backup=True)
        self.assertEqual(res_up["status"], "applied")
        self.assertTrue(os.path.exists(res_up["backup_path"]))
        self.assertIn("dossiers.confidence_score", res_up["added_columns"])
        self.assertIn("watched_urls.tags_json", res_up["added_columns"])

        # Idempotent second run
        res_up2 = migrations.up(self.db_path, create_backup=False)
        self.assertEqual(res_up2["status"], "already_applied")
        self.assertEqual(res_up2["added_columns"], [])

        # Insert row before down() to verify data preservation
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, event_date, confidence_score, created_at, updated_at)
                VALUES ('mig-test', 'Migration Preservation Brief', 'energy', '2026-12-21', 0.91, ?, ?)
                """,
                (now, now),
            )
            conn.commit()
        finally:
            conn.close()

        res_down = migrations.down(self.db_path, create_backup=True)
        self.assertEqual(res_down["status"], "reverted")
        self.assertTrue(os.path.exists(res_down["backup_path"]))
        self.assertIn("dossiers.confidence_score", res_down["removed_columns"])

        conn = db.get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT title FROM dossiers WHERE slug = 'mig-test'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["title"], "Migration Preservation Brief")
            chk = conn.execute("PRAGMA integrity_check;").fetchone()[0]
            self.assertEqual(str(chk).lower(), "ok")
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 4. SSRF Guard (IPs, IPv6-Mapped, CGNAT, Metadata, Redirects, Max Bytes)
    # ------------------------------------------------------------------
    def test_04_ssrf_guard_blocks_internal_and_redirects(self):
        blocked_urls = [
            "http://127.0.0.1:8000/admin",
            "http://10.0.0.5/internal",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/cgnat",
            "http://[::ffff:127.0.0.1]/loopback",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://printer.local/status",
            "https://user:secret@example.com/feed.xml",
            "file:///etc/passwd",
        ]
        for bad in blocked_urls:
            with self.assertRaises(ValueError, msg=f"Should have blocked {bad}"):
                db.resolve_and_validate_external_url(bad, require_https=False)

        self.assertEqual(db.sanitize_http_url("javascript:alert(1)"), "")
        self.assertEqual(db.sanitize_http_url("https://example.org/a"), "https://example.org/a")

        # Redirect from public host to loopback must be blocked
        def fake_req_redirect(url, **kwargs):
            return _FakeResponse(status_code=302, headers={"Location": "http://127.0.0.1/secret"})

        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            with self.assertRaises(ValueError):
                db.safe_http_request(fake_req_redirect, "https://example.com/start", max_redirects=2)

        # Cross-origin redirect must strip Authorization header
        seen_headers = []

        def fake_req_cross_origin(url, **kwargs):
            seen_headers.append((url, dict(kwargs.get("headers") or {})))
            if "origin-a.example" in url:
                return _FakeResponse(status_code=302, headers={"Location": "https://origin-b.example/final"})
            return _FakeResponse(status_code=200, content=b"ok")

        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            resp = db.safe_http_request(
                fake_req_cross_origin,
                "https://origin-a.example/start",
                headers={"Authorization": "Bearer secret", "User-Agent": "Meridian/1.0"},
            )
            self.assertEqual(resp.status_code, 200)
            self.assertIn("Authorization", seen_headers[0][1])
            self.assertNotIn("Authorization", seen_headers[1][1])

        # Max bytes cap enforcement
        def fake_req_huge(url, **kwargs):
            return _FakeResponse(status_code=200, content=b"x" * 2048)

        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            with self.assertRaises(ValueError):
                db.safe_http_request(fake_req_huge, "https://example.com/huge", max_bytes=1024)

    # ------------------------------------------------------------------
    # 5. RSS Parsing, Boilerplate Cleaning & Fuzzy Wire Deduplication
    # ------------------------------------------------------------------
    def test_05_rss_parser_and_fuzzy_wire_dedupe(self):
        rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel><title>WTO News</title>
        <item>
            <title>WTO Panel Reviews US-India Steel and Aluminum Tariff Schedule</title>
            <link>https://www.wto.org/news/2026/tariff-review/?utm_source=rss&amp;fbclid=abc123</link>
            <description><![CDATA[<script>alert(1)</script><p>The WTO dispute panel opened consultations between New Delhi and Washington on steel duties. Appeared first on WTO.</p>]]></description>
            <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>
        </item>
        </channel></rss>"""

        feed_meta = {"name": "WTO News", "tier": 1, "region": "GLOBAL", "default_pillar": "trade"}
        parsed = harvester.parse_feed_content(rss_xml, feed_meta)
        self.assertEqual(len(parsed), 1)
        art = parsed[0]
        self.assertEqual(art["url"], "https://www.wto.org/news/2026/tariff-review")
        self.assertNotIn("<script>", art["summary"])
        self.assertNotIn("Appeared first", art["summary"])
        self.assertEqual(art["pillar"], "trade")
        self.assertIn("IND", art["countries"])
        self.assertIn("USA", art["countries"])

        # Add a Tier-2 syndicated fuzzy duplicate with different URL & publisher suffix
        dup_item = dict(art)
        dup_item["id"] = harvester.article_id_for_url("https://wire.example.com/story-2")
        dup_item["url"] = "https://wire.example.com/story-2"
        dup_item["source_name"] = "Global Wire"
        dup_item["source_tier"] = 2
        dup_item["title"] = "WTO Panel Reviews US-India Steel and Aluminum Tariff Schedule - Global Wire"
        dup_item["title_norm"] = harvester.normalize_title(dup_item["title"])

        stats = harvester.ingest_articles([art, dup_item], db_path=self.db_path)
        self.assertEqual(stats["inserted"], 1)
        self.assertEqual(stats["skipped_fuzzy"], 1)

        # Re-ingesting exact same URL must skip via URL dedupe
        stats2 = harvester.ingest_articles([art], db_path=self.db_path)
        self.assertEqual(stats2["inserted"], 0)
        self.assertEqual(stats2["skipped_url"], 1)

    # ------------------------------------------------------------------
    # 6. Local TF-IDF + Entity Event Clustering into Dossiers
    # ------------------------------------------------------------------
    def test_06_tfidf_entity_clustering_and_attachment(self):
        sample_articles = [
            {
                "id": "art_tariff_1",
                "title": "US and India Open Bilateral Tariff Talks on Critical Minerals",
                "summary": "Washington and New Delhi launched trade negotiations covering critical mineral tariffs and export controls.",
                "body_excerpt": "Washington and New Delhi launched trade negotiations covering critical mineral tariffs.",
                "url": "https://www.wto.org/news/us-india-minerals-1",
                "source_name": "WTO News",
                "source_tier": 1,
                "region": "INDO_PACIFIC",
                "pillar": "trade",
                "countries": ["IND", "USA"],
                "published_at": "2026-12-20T08:00:00+00:00",
                "title_norm": harvester.normalize_title("US and India Open Bilateral Tariff Talks on Critical Minerals"),
                "content_hash": "h1",
            },
            {
                "id": "art_tariff_2",
                "title": "New Delhi Seeks Tariff Relief in Critical Mineral Supply Chain Pact With Washington",
                "summary": "Indian trade negotiators press US counterparts on bilateral tariff relief for critical minerals and semiconductor inputs.",
                "body_excerpt": "Indian trade negotiators press US counterparts on bilateral tariff relief.",
                "url": "https://www.thehindu.com/intl/mineral-pact-2",
                "source_name": "The Hindu International",
                "source_tier": 2,
                "region": "INDO_PACIFIC",
                "pillar": "trade",
                "countries": ["IND", "USA"],
                "published_at": "2026-12-20T14:00:00+00:00",
                "title_norm": harvester.normalize_title("New Delhi Seeks Tariff Relief in Critical Mineral Supply Chain Pact With Washington"),
                "content_hash": "h2",
            },
            {
                "id": "art_lng_1",
                "title": "European Union LNG Storage Levels Drop Amid Cold Snap and Pipeline Maintenance",
                "summary": "European natural gas storage withdrawals accelerated as Norway pipeline maintenance tightened LNG cargoes.",
                "body_excerpt": "European natural gas storage withdrawals accelerated.",
                "url": "https://www.dw.com/en/eu-lng-storage-1",
                "source_name": "Deutsche Welle World",
                "source_tier": 2,
                "region": "EU",
                "pillar": "energy",
                "countries": ["EUR", "NOR"],
                "published_at": "2026-12-20T16:00:00+00:00",
                "title_norm": harvester.normalize_title("European Union LNG Storage Levels Drop Amid Cold Snap and Pipeline Maintenance"),
                "content_hash": "h3",
            },
        ]

        ing = harvester.ingest_articles(sample_articles, db_path=self.db_path)
        self.assertEqual(ing["inserted"], 3)

        cl_stats = clusterer.cluster_articles_into_dossiers(db_path=self.db_path)
        # 2 US-India tariff articles -> 1 dossier; 1 EU LNG article -> 1 dossier
        self.assertEqual(cl_stats["created_dossiers"], 2)
        self.assertEqual(cl_stats["attached_articles"], 3)

        conn = db.get_db_connection(self.db_path)
        try:
            dossiers = [dict(r) for r in conn.execute("SELECT * FROM dossiers ORDER BY source_count DESC").fetchall()]
            self.assertEqual(len(dossiers), 2)
            top = dossiers[0]
            self.assertEqual(top["source_count"], 2)
            self.assertEqual(top["pillar"], "trade")
            # Must prefer Tier-1 WTO headline
            self.assertEqual(top["title"], "US and India Open Bilateral Tariff Talks on Critical Minerals")
            self.assertEqual(json.loads(top["countries_json"]), ["IND", "USA"])
        finally:
            conn.close()

        # Follow-up article should attach to existing US-India tariff dossier rather than create a 3rd dossier
        followup = {
            "id": "art_tariff_3",
            "title": "Bilateral Critical Minerals Tariff Framework Drafted by US and India",
            "summary": "Officials in Washington and New Delhi circulated a draft tariff framework for critical mineral exports.",
            "body_excerpt": "Officials circulated a draft tariff framework.",
            "url": "https://feeds.bbci.co.uk/news/world/us-india-framework-3",
            "source_name": "BBC World",
            "source_tier": 2,
            "region": "INDO_PACIFIC",
            "pillar": "trade",
            "countries": ["IND", "USA"],
            "published_at": "2026-12-21T09:00:00+00:00",
            "title_norm": harvester.normalize_title("Bilateral Critical Minerals Tariff Framework Drafted by US and India"),
            "content_hash": "h4",
        }
        harvester.ingest_articles([followup], db_path=self.db_path)
        cl_stats2 = clusterer.cluster_articles_into_dossiers(db_path=self.db_path)
        self.assertEqual(cl_stats2["created_dossiers"], 0)
        self.assertEqual(cl_stats2["attached_articles"], 1)

        conn = db.get_db_connection(self.db_path)
        try:
            row = conn.execute("SELECT source_count FROM dossiers WHERE pillar = 'trade'").fetchone()
            self.assertEqual(int(row["source_count"]), 3)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
