"""
Meridian — Phase 11 Tests:
  - SSRF-safe full-article text reader
  - IMF PortWatch Maritime Chokepoints connector + SQLite cache
  - What-If Shock Calculator (oil / tariff / policy rate)
  - 7-Layer Deep Intelligence Brief synthesis + ZeroGPU Number Lock
  - Regional Framing ("How Capitals Frame This") & Radical Honesty ("What We Don't Know Yet")
  - Living Brief Changelog, /deepen API, /export.md Markdown export, XSS & Clean UI checks
"""

import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

os.environ["MERIDIAN_TESTING"] = "1"

import config
import db
import deep_analysis
import visuals
from connectors import portwatch


class TestPhase11DeepAnalysisAndPortWatch(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase11.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def _seed_oil_hormuz_dossier(self) -> int:
        now = db.utc_now_iso()
        conn = db.get_db_connection(self.db_path)
        try:
            cur = conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    brief_bullets_json, confirmed_json, unverified_json, timeline_json,
                    quotes_json, impact_matrix_json, source_count, impact_score,
                    impact_breakdown_json, regions_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, 3, 82, ?, ?, ?, ?)
                """,
                (
                    "hormuz-tanker-crisis",
                    "Strait of Hormuz tanker disruption lifts Brent crude risk for India and Europe",
                    "energy",
                    "MENA",
                    json.dumps(["IND", "IRN", "USA"]),
                    "2026-12-20",
                    json.dumps(["Tanker transit risk rose sharply in the Strait of Hormuz."]),
                    json.dumps(["Official maritime advisories confirmed heightened escort protocols."]),
                    json.dumps([]),
                    json.dumps([{"date": "2026-12-20", "source": "Reuters", "headline": "Hormuz tanker alert", "source_tier": 2, "url": "https://reuters.com/hormuz"}]),
                    json.dumps([]),
                    json.dumps({"immediate": [], "medium_term": [], "structural": [], "watch_triggers": [{"date": "2026-12-28", "event": "OPEC+ review", "url": "https://www.opec.org/"}]}),
                    json.dumps({"corroboration": 28, "official": 18, "geo_weight": 22, "shock": 14}),
                    json.dumps(["MENA", "INDO_PACIFIC", "US"]),
                    now,
                    now,
                ),
            )
            did = int(cur.lastrowid)
            articles = [
                ("a1", "Strait of Hormuz tanker alerts lift Brent crude by $12 per barrel", "Shipping insurers raised war-risk premiums across the Persian Gulf corridor.", "Tankers transiting the Strait of Hormuz face heightened escort delays after naval warnings. Refiners in India and Europe are evaluating strategic crude reserves.", "https://reuters.com/hormuz-1", "Reuters", 2, "US", "energy", json.dumps(["USA", "IRN"])),
                ("a2", "India energy ministry reviews crude reserves amid Hormuz tensions", "New Delhi officials said India holds strategic reserves covering imports.", "India's petroleum ministry confirmed refiners have diversified crude sourcing while monitoring Strait of Hormuz tanker flows.", "https://thehindu.com/hormuz-india", "The Hindu", 2, "INDO_PACIFIC", "energy", json.dumps(["IND", "IRN"])),
                ("a3", "Gulf maritime authority issues Strait of Hormuz navigation notice", "Official maritime advisory warns commercial tankers to follow corridor guidance.", "The regional maritime authority published an official navigation advisory instructing commercial vessels to maintain transponder reporting.", "https://www.opec.org/notice", "OPEC Press", 1, "MENA", "energy", json.dumps(["IRN"])),
            ]
            for aid, t, s, b, u, sn, tier, reg, pil, cj in articles:
                conn.execute(
                    """
                    INSERT INTO articles (
                        id, title, summary, body_excerpt, url, source_name, source_tier,
                        region, pillar, countries_json, published_at, first_seen_at,
                        title_norm, content_hash, dossier_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (aid, t, s, b, u, sn, tier, reg, pil, cj, "2026-12-20T10:00:00Z", now, t.lower(), aid, did),
                )
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit, period,
                    country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (did, "Crude Oil, Brent", "$82.50 / bbl", 82.50, "USD/bbl", "2026-11", "", "World Bank Commodity Markets", "https://www.worldbank.org/commodities", now),
            )
            conn.execute(
                """
                INSERT INTO dossier_facts (
                    dossier_id, metric_name, metric_value, raw_value, unit, period,
                    country_iso3, dataset_name, source_url, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (did, "India Net Energy Imports (% of Energy Use)", "38.4%", 38.4, "%", "2024", "IND", "World Bank Open Data", "https://api.worldbank.org/", now),
            )
            conn.commit()
            return did
        finally:
            conn.close()

    def test_01_full_text_reader_blocks_ssrf_and_extracts_clean_paragraphs(self):
        # SSRF blocked cleanly
        self.assertEqual(deep_analysis.fetch_article_full_text("http://127.0.0.1:8080/admin"), "")
        self.assertEqual(deep_analysis.fetch_article_full_text("http://169.254.169.254/latest/meta-data/"), "")

        sample_html = """
        <html><body>
          <nav><p>Subscribe now to unlock unlimited access across all sections and archives.</p></nav>
          <article>
            <p>Trade ministers from India and the European Union concluded their ninth technical round in Brussels on tariff reductions covering industrial machinery and pharmaceuticals.</p>
            <p>Officials confirmed that customs valuation rules and origin verification protocols will be published ahead of the next ministerial review scheduled for March 2027.</p>
            <script>alert('xss')</script>
          </article>
        </body></html>
        """
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.headers = {"Content-Type": "text/html; charset=utf-8"}
        mock_resp.text = sample_html
        with patch("deep_analysis.db.safe_http_request", return_value=mock_resp):
            txt = deep_analysis.fetch_article_full_text("https://example.org/trade-round")
        self.assertIn("ninth technical round in Brussels", txt)
        self.assertNotIn("Subscribe now", txt)
        self.assertNotIn("alert('xss')", txt)

    def test_02_imf_portwatch_connector_parses_and_caches(self):
        feats = []
        # 40 days of synthetic daily transits (prior 30d = 100/day, latest 7d = 80/day => -20.0%)
        for i in range(1, 31):
            feats.append({
                "attributes": {
                    "date": f"2026-10-{i:02d}",
                    "portname": "Strait of Hormuz",
                    "n_total": 100,
                    "n_tanker": 55,
                    "n_container": 20,
                    "capacity": 4000000,
                }
            })
        for i in range(1, 11):
            feats.append({
                "attributes": {
                    "date": f"2026-11-{i:02d}",
                    "portname": "Strait of Hormuz",
                    "n_total": 80,
                    "n_tanker": 42,
                    "n_container": 16,
                    "capacity": 3200000,
                }
            })
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"features": feats}

        with patch("connectors.portwatch.safe_http_request", return_value=mock_resp) as m_req:
            res1 = portwatch.fetch_chokepoint_transits("hormuz", days=60, db_path=self.db_path)
            res2 = portwatch.fetch_chokepoint_transits("hormuz", days=60, db_path=self.db_path)
            self.assertEqual(m_req.call_count, 1)  # Second call hit SQLite cache

        self.assertEqual(res1["chokepoint"], "Strait of Hormuz")
        self.assertEqual(len(res1["facts"]), 2)
        self.assertIn("80.0 ships/day", res1["facts"][0]["metric_value"])
        self.assertIn("-18.4%", res1["facts"][0]["metric_value"])
        self.assertEqual(len(res1["series"]), 3)
        self.assertEqual(res1["series"][0]["name"], "All Vessels")
        self.assertEqual(res1, res2)

    def test_03_chokepoint_detection_and_shock_simulators(self):
        self.assertEqual(visuals.detect_chokepoints("Tanker attacks in Red Sea and Strait of Hormuz"), ["hormuz", "bab_el_mandeb"])

        oil_sim = visuals.build_shock_simulator(
            {"title": "Hormuz oil shock"},
            [{"metric_name": "Crude Oil, Brent", "raw_value": 82.5, "period": "2026-11", "dataset_name": "World Bank"}],
            ["oil"],
        )
        self.assertIsNotNone(oil_sim)
        self.assertEqual(oil_sim["kind"], "oil_shock")
        self.assertEqual(oil_sim["base_value"], 82.5)

        tariff_sim = visuals.build_shock_simulator(
            {"title": "US-India tariff review"},
            [{"metric_name": "USA Goods Exports to IND", "raw_value": 45.2, "period": "2025", "dataset_name": "UN Comtrade"}],
            ["bilateral_trade"],
        )
        self.assertIsNotNone(tariff_sim)
        self.assertEqual(tariff_sim["kind"], "tariff_shock")

        rate_sim = visuals.build_shock_simulator(
            {"title": "RBI holds policy rate"},
            [{"metric_name": "India Central Bank Policy Rate", "raw_value": 6.5, "period": "2026-10", "dataset_name": "BIS"}],
            ["rates_inflation"],
        )
        self.assertIsNotNone(rate_sim)
        self.assertEqual(rate_sim["kind"], "rate_shock")

        self.assertIsNone(visuals.build_shock_simulator({"title": "Diplomatic summit"}, [], ["pure_diplomacy"]))

    def test_04_deep_analysis_generation_and_zerogpu_number_lock(self):
        did = self._seed_oil_hormuz_dossier()

        # Simulate ZeroGPU returning a hallucinated stat (99.4%) in bottom_line,
        # while returning a grounded stat ($82.50) in trigger
        fake_pass_a = json.dumps({
            "bottom_line": "Oil spiked 99.4% overnight causing a fictional $999 billion crash.",
            "trigger": "Tanker transit risk rose in the Strait of Hormuz with Brent anchored at $82.50 [Reuters].",
            "mechanics": "War-risk insurance premiums and tanker escort delays directly affect India and Europe crude supply [The Hindu].",
            "transmission": [
                {"stage": "1. Trigger", "detail": "Hormuz maritime warnings."},
                {"stage": "2. Shipping", "detail": "Tanker delays and higher war-risk insurance."},
                {"stage": "3. Pricing", "detail": "Brent crude reprices from $82.50 baseline."},
                {"stage": "4. Impact", "detail": "Net importers absorb higher import bills."},
            ],
        })
        fake_pass_b = json.dumps({
            "winners": ["Non-Gulf upstream oil producers gain spare-capacity pricing leverage."],
            "losers": ["Net crude importers like India face higher import costs."],
            "scenarios": [
                {"path": "Baseline Path", "tag": "Most Likely", "summary": "Escort delays persist around $82.50 Brent.", "trigger": "Watch: Daily Hormuz tanker transits."},
                {"path": "Escalation Path", "tag": "Tail Risk", "summary": "Hallucinated 777% spike shuts all shipping.", "trigger": "Watch: Insurer suspension."},
                {"path": "Off-Ramp Path", "tag": "De-escalation", "summary": "Maritime guarantees normalize vessel flows.", "trigger": "Watch: Joint naval communiqué."},
            ],
        })

        with patch("ai_analyst.is_zerogpu_ai_enabled", return_value=True), \
             patch("ai_analyst.run_zerogpu_chat", side_effect=[fake_pass_a, fake_pass_b]):
            res = deep_analysis.generate_deep_analysis(did, fetch_full_text=False, allow_llm=True, db_path=self.db_path)

        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["analysis_mode"], "zerogpu-deep")

        loaded = deep_analysis.load_deep_analysis(did, db_path=self.db_path)
        self.assertIsNotNone(loaded)
        # Hallucinated numbers 99.4% and 777% MUST be blocked by Number Lock!
        self.assertNotIn("99.4%", loaded["bottom_line"])
        self.assertNotIn("777%", loaded["scenarios"][1]["summary"])
        # Grounded $82.50 passes cleanly
        self.assertIn("$82.50", loaded["narrative"]["trigger"])
        # Regional framing & actors & changelog populated
        self.assertGreaterEqual(len(loaded["regional_framing"]["blocs"]), 3)
        self.assertGreaterEqual(len(loaded["actors"]), 2)
        updates = deep_analysis.get_dossier_updates(did, db_path=self.db_path)
        self.assertGreaterEqual(len(updates), 1)

    def test_05_http_brief_7_layers_deepen_and_markdown_export(self):
        from fastapi.testclient import TestClient
        import app as meridian_app

        did = self._seed_oil_hormuz_dossier()
        deep_analysis.generate_deep_analysis(did, fetch_full_text=False, allow_llm=False, db_path=self.db_path)

        client = TestClient(meridian_app.app)
        resp = client.get("/brief/hormuz-tanker-crisis")
        self.assertEqual(resp.status_code, 200)
        html = resp.text

        # All flagship 7-layer + unbeatable sections present
        for expected in (
            "THE BOTTOM LINE",
            "What-If Crude Oil Shock Calculator",
            "Deep Intelligence Brief",
            "Who Is Involved &amp; What They Hold",
            "How This Hits the Real World",
            "What Happens Next &mdash; 3 Possible Paths",
            "How Different Regions Report This",
            "WHAT WE DON'T KNOW YET",
            "Living Brief Log",
            "Copy Full Brief",
            "Copy Citation",
        ):
            self.assertIn(expected, html, f"Missing expected section: {expected}")
        self.assertNotIn("Print / PDF", html)

        # Zero internal dev jargon
        for banned in ("SSRF-GUARDED", "Qwen2.5-3B", "deterministic", "UNGROUNDED STRIPPED"):
            self.assertNotIn(banned, html)

        # Markdown export endpoint works cleanly
        md_resp = client.get("/api/v1/dossiers/hormuz-tanker-crisis/export.md")
        self.assertEqual(md_resp.status_code, 200)
        self.assertIn("text/markdown", md_resp.headers.get("content-type", ""))
        self.assertIn("# Strait of Hormuz tanker disruption", md_resp.text)
        self.assertIn("## Auditable Fact & Number Sheet", md_resp.text)
        self.assertIn("$82.50 / bbl", md_resp.text)

        # On-demand deepen endpoint works cleanly (returns cached immediately)
        dp_resp = client.post("/api/v1/dossiers/hormuz-tanker-crisis/deepen")
        self.assertEqual(dp_resp.status_code, 200)
        self.assertEqual(dp_resp.json().get("status"), "ok")


if __name__ == "__main__":
    unittest.main()
