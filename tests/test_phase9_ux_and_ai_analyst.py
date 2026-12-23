"""
Phase 9 Unit Tests — Grounded ZeroGPU AI Analyst (Number Lock + SQLite Cache),
Noise Title Filtering, Global Pulse KPI Strip, and Dossier Scannable UX.
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import ai_analyst
import app as app_mod
import db
import harvester


class TestPhase9UXAndAIAnalyst(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        self._prev_disable = os.environ.get("MERIDIAN_DISABLE_WORKER")
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p9_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p9.db")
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

    def _seed_brief(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    impact_score, impact_breakdown_json, brief_bullets_json, impact_matrix_json,
                    created_at, updated_at
                ) VALUES (?, ?, 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-21', 'active', 84, ?, ?, ?, ?, ?)
                """,
                (
                    "india-us-chips-2026",
                    "India and US Finalize Semiconductor Tariff Framework",
                    json.dumps({"corroboration": 25, "official": 20, "geo_weight": 20, "shock": 19}),
                    json.dumps(["Bilateral trade reached $118.2B in 2024.", "Tariff exemptions target chip packaging."]),
                    json.dumps({"immediate": ["0-30 days: Customs alignment."], "medium_term": ["3-12 months: Supply shift."], "structural": ["1-5 years: Fab expansion."], "watch_triggers": []}),
                    now,
                    now,
                ),
            )
            did = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO dossier_facts (dossier_id, metric_name, metric_value, raw_value, unit, period, country_iso3, dataset_name, source_url, fetched_at)
                VALUES (?, 'India-US Bilateral Goods Trade', '$118.2B', 118200000000, 'USD', '2024', 'IND', 'UN Comtrade', 'https://comtradeplus.un.org/', ?)
                """,
                (did, now),
            )
            conn.commit()
            return did
        finally:
            conn.close()

    def test_01_noise_filter_drops_travel_advice_and_mergers(self):
        rss = b"""<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>UK FCDO</title>
        <item><title>Papua New Guinea travel advice</title><link>https://gov.uk/png-travel</link><description>Updated travel info.</description></item>
        <item><title>Commission unconditionally approves Toyota acquisition of joint control</title><link>https://ec.europa.eu/merger1</link><description>Merger clearance.</description></item>
        <item><title>UK Imposes New Sanctions on Russian Shadow Fleet Oil Tankers</title><link>https://gov.uk/ru-sanctions</link><description>Sanctions target oil tankers.</description></item>
        </channel></rss>"""
        items = harvester.parse_feed_content(rss, {"name": "UK FCDO", "tier": 1, "region": "EU", "default_pillar": "sanctions"})
        self.assertEqual(len(items), 1)
        self.assertIn("Sanctions", items[0]["title"])

    def test_02_ask_ai_analyst_number_lock_and_cache(self):
        did = self._seed_brief()

        # Mock ZeroGPU returning 1 grounded line + 1 hallucinated number line
        fake_llm_resp = (
            "- Bilateral trade between India and the US stood at $118.2B in 2024.\n"
            "- Secret tariffs will wipe out $999B and 77.4% of GDP next week."
        )
        with patch("ai_analyst.is_zerogpu_ai_enabled", return_value=True), \
             patch("ai_analyst.run_zerogpu_chat", return_value=fake_llm_resp):
            res1 = self.client.post("/api/v1/dossiers/india-us-chips-2026/ask", json={"lens": "plain_english"})
            self.assertEqual(res1.status_code, 200)
            d1 = res1.json()
            self.assertIn("$118.2B", d1["answer"])
            self.assertNotIn("999B", d1["answer"])
            self.assertNotIn("77.4%", d1["answer"])
            self.assertEqual(d1["numbers_stripped"], 1)
            self.assertFalse(d1["cached"])

        # Second call returns instantly from SQLite cache
        res2 = self.client.post("/api/v1/dossiers/india-us-chips-2026/ask", json={"lens": "plain_english"})
        self.assertEqual(res2.status_code, 200)
        self.assertTrue(res2.json()["cached"])

    def test_03_clean_user_facing_ui_no_dev_jargon(self):
        self._seed_brief()

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("IMPACT 84/100", home.text)
        # Ensure internal dev jargon is removed from public UI
        for forbidden in ("/health", "SSRF", "UNGROUNDED STRIPPED", "Qwen2.5-3B", "GLOBALLY DEDUPLICATED", "JSON Feed"):
            self.assertNotIn(forbidden, home.text)

        detail = self.client.get("/brief/india-us-chips-2026")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("Ask Meridian Analyst", detail.text)
        self.assertIn("30-Sec Plain English", detail.text)
        self.assertIn("horizon-immediate", detail.text)
        self.assertIn("horizon-structural", detail.text)
        for forbidden in ("UNGROUNDED STRIPPED", "Qwen2.5-3B", "Corroboration:", "deterministic", "No verbatim primary quotes"):
            self.assertNotIn(forbidden, detail.text)

        wt = self.client.get("/watcher")
        self.assertEqual(wt.status_code, 200)
        for forbidden in ("SSRF-GUARDED", "GLOBALLY DEDUPLICATED", "/health"):
            self.assertNotIn(forbidden, wt.text)

    def test_04_split_ai_budget_and_worker_ai_upgrade_pass(self):
        did = self._seed_brief()

        # Verify split daily budget reserves reader capacity after background cap is reached
        with patch.dict(os.environ, {"MERIDIAN_AI_DAILY_CAP": "5", "MERIDIAN_AI_BG_DAILY_CAP": "2"}):
            self.assertTrue(ai_analyst._consume_daily_budget(db_path=self.db_path, kind="background", cost=2))
            # Background is now at its 2/day cap -> blocked
            self.assertFalse(ai_analyst._consume_daily_budget(db_path=self.db_path, kind="background", cost=1))
            # Live readers still have reserved calls up to 5/day -> allowed!
            self.assertTrue(ai_analyst._consume_daily_budget(db_path=self.db_path, kind="reader", cost=1))
            st = ai_analyst.ai_status(self.db_path)
            self.assertEqual(st["calls_today"], 3)
            self.assertEqual(st["daily_cap"], 5)
            self.assertEqual(st["bg_daily_cap"], 2)

        # Seed a deterministic deep analysis and verify Cycle 2+ upgrades it to Qwen2.5-3B + zerogpu-deep
        import deep_analysis
        import worker as worker_mod

        deep_analysis.generate_deep_analysis(did, fetch_full_text=False, allow_llm=False, db_path=self.db_path)
        before = deep_analysis.load_deep_analysis(did, db_path=self.db_path)
        self.assertEqual(before["analysis_mode"], "deterministic")

        fake_synth = json.dumps({
            "brief_bullets": [
                "India and the United States finalized a semiconductor tariff framework.",
                "Bilateral goods trade stood at $118.2B in 2024.",
            ],
            "confirmed": ["Bilateral trade stood at $118.2B in 2024."],
            "unverified": [],
            "quotes": [],
            "impact_matrix": {
                "immediate": ["0-30 days: Customs teams align tariff codes."],
                "medium_term": ["3-12 months: Chip packaging investment adjusts."],
                "structural": ["1-5 years: Indo-Pacific supply chains deepen."],
                "watch_triggers": [],
            },
        })
        fake_pass_a = json.dumps({
            "bottom_line": "India and the US aligned semiconductor tariff rules backed by $118.2B in bilateral trade.",
            "trigger": "Both governments finalized a framework targeting chip packaging.",
            "mechanics": "Lower duties ease cross-border semiconductor component flows.",
            "transmission": [
                {"stage": "1. Trigger", "detail": "Tariff framework finalized."},
                {"stage": "2. Channel", "detail": "Customs and chip supply desks adjust."},
                {"stage": "3. Market/Policy", "detail": "Packaging firms re-price supply chains."},
                {"stage": "4. Impact", "detail": "Bilateral $118.2B trade corridor strengthens."},
            ],
        })
        fake_pass_b = json.dumps({
            "winners": ["Indian chip assembly and US equipment exporters gain clearer tariff rules."],
            "losers": ["Rival higher-tariff supply corridors face stiffer competition."],
            "scenarios": [
                {"path": "Baseline Path", "tag": "Most Likely", "summary": "Steady rollout across chip packaging.", "trigger": "Watch: Customs schedule."},
                {"path": "Escalation Path", "tag": "Tail Risk", "summary": "Disputes slow exemptions.", "trigger": "Watch: WTO filings."},
                {"path": "Off-Ramp Path", "tag": "De-escalation", "summary": "Broader tech tariff accord.", "trigger": "Watch: Joint summit."},
            ],
        })

        wk = worker_mod.MeridianWorker(db_path=self.db_path)
        wk._cycles_completed = 1  # Simulate Cycle 2+
        with patch("ai_analyst.is_zerogpu_ai_enabled", return_value=True), \
             patch("ai_analyst.run_zerogpu_chat", side_effect=[fake_synth, fake_pass_a, fake_pass_b]):
            res = wk.run_cycle_once(skip_harvest=True, skip_facts=True)
            self.assertEqual(res.get("ai_upgraded"), 1)

        after_deep = deep_analysis.load_deep_analysis(did, db_path=self.db_path)
        self.assertEqual(after_deep["analysis_mode"], "zerogpu-deep")
        conn = db.get_db_connection(self.db_path)
        try:
            smode = conn.execute("SELECT synthesis_mode FROM dossiers WHERE id = ?", (did,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(smode, "qwen2.5-3b")

        # Verify Cycle 3 does NOT downgrade an already-upgraded qwen2.5-3b brief back to deterministic
        wk.run_cycle_once(skip_harvest=True, skip_facts=True)
        conn = db.get_db_connection(self.db_path)
        try:
            smode_after = conn.execute("SELECT synthesis_mode FROM dossiers WHERE id = ?", (did,)).fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(smode_after, "qwen2.5-3b")


if __name__ == "__main__":
    unittest.main()
