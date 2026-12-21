"""
Phase 3 Unit Tests — Local LLM Synthesizer (Qwen2.5-3B + Deterministic Fallback),
3-Horizon Future Impact Engine, Number/Quote Lock Gating, and Non-Blocking Worker.
"""

import json
import os
import tempfile
import time
import unittest

import clusterer
import db
import harvester
import synthesizer
import worker


class _FakeReadyRuntime(synthesizer.LocalLLMRuntime):
    def __init__(self, mock_output):
        super().__init__()
        self._mock_output = mock_output

    def status(self):
        return {"enabled": True, "status": "ready", "ready": True, "error": ""}

    def generate_json(self, system_prompt, user_prompt, max_tokens=900):
        return self._mock_output


class TestPhase3SynthesizerAndWorker(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        os.environ["MERIDIAN_TESTING"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p3_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p3.db")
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

    def _seed_dossier_with_articles_and_facts(self) -> int:
        arts = [
            {
                "id": "p3_art_1",
                "title": "WTO Opens Consultation on US-India Semiconductor Tariff Schedule",
                "summary": "The WTO published formal consultation filings ahead of the 2027-01-15 deadline.",
                "body_excerpt": 'Officials said: "Bilateral tariff stability is essential for resilient Indo-Pacific semiconductor supply chains." Proposed duties stand at 15%.',
                "url": "https://www.wto.org/news/us-india-semi-2026",
                "source_name": "WTO News",
                "source_tier": 1,
                "region": "INDO_PACIFIC",
                "pillar": "trade",
                "countries": ["IND", "USA"],
                "published_at": "2026-12-20T10:00:00+00:00",
                "title_norm": harvester.normalize_title("WTO Opens Consultation on US-India Semiconductor Tariff Schedule"),
                "content_hash": "p3h1",
            },
            {
                "id": "p3_art_2",
                "title": "New Delhi Exporters Assess Proposed US Tariff Schedule Ahead of January Review",
                "summary": "Industry groups in New Delhi are preparing submissions for the bilateral semiconductor tariff review.",
                "body_excerpt": "Industry groups in New Delhi are preparing submissions for the bilateral semiconductor tariff review.",
                "url": "https://www.thehindu.com/intl/us-india-semi-review",
                "source_name": "The Hindu International",
                "source_tier": 2,
                "region": "INDO_PACIFIC",
                "pillar": "trade",
                "countries": ["IND", "USA"],
                "published_at": "2026-12-21T08:00:00+00:00",
                "title_norm": harvester.normalize_title("New Delhi Exporters Assess Proposed US Tariff Schedule Ahead of January Review"),
                "content_hash": "p3h2",
            },
        ]
        harvester.ingest_articles(arts, db_path=self.db_path)
        clusterer.cluster_articles_into_dossiers(db_path=self.db_path)

        conn = db.get_db_connection(self.db_path)
        try:
            did = int(conn.execute("SELECT id FROM dossiers LIMIT 1").fetchone()["id"])
            now = db.utc_now_iso()
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit,
                    period, country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    "India–United States Bilateral Goods Trade",
                    "$118.2B",
                    118_200_000_000.0,
                    "USD",
                    "2024",
                    "IND",
                    "UN Comtrade",
                    "https://comtradeplus.un.org/",
                    now,
                ),
            )
            conn.commit()
            return did
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Deterministic Fallback Synthesizer (Zero LLM Latency)
    # ------------------------------------------------------------------
    def test_01_deterministic_synthesis_and_quote_extraction(self):
        did = self._seed_dossier_with_articles_and_facts()
        disabled_rt = synthesizer.LocalLLMRuntime()
        res = synthesizer.synthesize_dossier(did, db_path=self.db_path, runtime=disabled_rt)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["synthesis_mode"], "deterministic")
        self.assertEqual(res["verification_status"], "verified")

        conn = db.get_db_connection(self.db_path)
        try:
            row = dict(conn.execute("SELECT * FROM dossiers WHERE id = ?", (did,)).fetchone())
        finally:
            conn.close()

        bullets = json.loads(row["brief_bullets_json"])
        confirmed = json.loads(row["confirmed_json"])
        quotes = json.loads(row["quotes_json"])
        matrix = json.loads(row["impact_matrix_json"])

        self.assertGreaterEqual(len(bullets), 2)
        self.assertTrue(any("$118.2B" in b for b in bullets))
        self.assertTrue(any("WTO News" in c for c in confirmed))
        self.assertEqual(len(quotes), 1)
        self.assertIn("resilient Indo-Pacific semiconductor supply chains", quotes[0]["quote"])
        self.assertTrue(len(matrix["immediate"]) >= 1)
        self.assertTrue(len(matrix["medium_term"]) >= 1)
        self.assertTrue(len(matrix["structural"]) >= 1)
        self.assertTrue(any(t["date"] == "2027-01-15" for t in matrix["watch_triggers"]))

    # ------------------------------------------------------------------
    # 2. Grounded Qwen2.5-3B JSON Output Passes Verification Cleanly
    # ------------------------------------------------------------------
    def test_02_qwen_grounded_json_passes_lock(self):
        did = self._seed_dossier_with_articles_and_facts()
        good_llm_json = {
            "brief_bullets": [
                "WTO opened formal consultations on the US-India semiconductor tariff schedule ahead of 2027-01-15.",
                "Bilateral goods trade between India and the United States totaled $118.2B in 2024 per UN Comtrade.",
                "Proposed duties under review stand at 15%.",
                "Exporters in New Delhi are preparing formal submissions for the review.",
            ],
            "confirmed": ["WTO News confirms formal tariff consultation filings."],
            "unverified": ["Exporters are still evaluating sector-level impacts."],
            "quotes": [
                {
                    "quote": "Bilateral tariff stability is essential for resilient Indo-Pacific semiconductor supply chains.",
                    "speaker": "WTO Trade Official",
                    "source": "WTO News",
                }
            ],
            "impact_matrix": {
                "immediate": ["0-30 days: Customs teams review the proposed 15% tariff schedule."],
                "medium_term": ["3-12 months: Exposure centers on the $118.2B bilateral trade corridor."],
                "structural": ["1-5 years: Semiconductor packaging shifts across Indo-Pacific hubs."],
                "watch_triggers": [{"date": "2027-01-15", "event": "WTO consultation deadline", "url": "https://www.wto.org/news/us-india-semi-2026"}],
            },
        }
        rt = _FakeReadyRuntime(good_llm_json)
        res = synthesizer.synthesize_dossier(did, db_path=self.db_path, runtime=rt)
        self.assertEqual(res["synthesis_mode"], "qwen2.5-3b")
        self.assertEqual(res["verification_status"], "verified")

    # ------------------------------------------------------------------
    # 3. Hallucinating LLM Output Is Stripped & Backfilled Deterministically
    # ------------------------------------------------------------------
    def test_03_hallucinating_llm_stripped_and_backfilled(self):
        did = self._seed_dossier_with_articles_and_facts()
        bad_llm_json = {
            "brief_bullets": [
                "Secret tariffs will destroy $999B of exports overnight.",
                "GDP will collapse by 47.3% next quarter.",
                "Tariffs could jump 250% by Monday.",
            ],
            "confirmed": ["WTO confirmed a $500B penalty."],
            "unverified": [],
            "quotes": [
                {"quote": "We will ban all trade immediately forever.", "speaker": "Fake", "source": "Hallucination"}
            ],
            "impact_matrix": {
                "immediate": ["0-30 days: Shipping costs spiked 888%."],
                "medium_term": [],
                "structural": [],
                "watch_triggers": [],
            },
        }
        rt = _FakeReadyRuntime(bad_llm_json)
        res = synthesizer.synthesize_dossier(did, db_path=self.db_path, runtime=rt)
        self.assertEqual(res["synthesis_mode"], "qwen2.5-3b")
        self.assertEqual(res["verification_status"], "stripped_partial")
        self.assertEqual(res["verifier_stats"]["quotes_stripped"], 1)
        self.assertGreaterEqual(res["verifier_stats"]["items_stripped"], 4)

        conn = db.get_db_connection(self.db_path)
        try:
            row = dict(conn.execute("SELECT * FROM dossiers WHERE id = ?", (did,)).fetchone())
            bullets = json.loads(row["brief_bullets_json"])
            quotes = json.loads(row["quotes_json"])
            # Backfilled from deterministic synthesizer so dossier is never blank
            self.assertGreaterEqual(len(bullets), 2)
            self.assertFalse(any("999" in b or "47.3" in b for b in bullets))
            self.assertEqual(len(quotes), 0)
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 4. Guardrail #1: Non-Blocking Startup & Serialized Worker Cycle
    # ------------------------------------------------------------------
    def test_04_worker_non_blocking_startup_and_cycle(self):
        self._seed_dossier_with_articles_and_facts()
        w = worker.MeridianWorker(db_path=self.db_path, interval_seconds=300)
        t0 = time.monotonic()
        w.start(run_loop=True)
        elapsed = time.monotonic() - t0
        try:
            self.assertLess(elapsed, 0.25)
            snap = w.health_snapshot()
            self.assertTrue(snap["worker_running"])
            self.assertIn("llm", snap)

            cycle_stats = w.run_cycle_once(skip_harvest=True, skip_facts=True)
            self.assertEqual(cycle_stats["synthesized"], 1)
            snap2 = w.health_snapshot()
            self.assertEqual(snap2["cycles_completed"], 1)
            self.assertTrue(bool(snap2["last_cycle_at"]))
        finally:
            w.stop()


if __name__ == "__main__":
    unittest.main()
