"""
Phase 2 Unit Tests — Official Data Connectors (World Bank, IMF, UN Comtrade,
Commodities/FX, Sanctions), SQLite api_cache, Fact/Chart Builder, and
Zero-Hallucination Deterministic Number & Verbatim Quote Lock.
"""

import io
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import openpyxl

import db
import facts
import verifier
from connectors import cache_get, cache_set
from connectors.commodities import fetch_fx_series, parse_pink_sheet_xlsx
from connectors.comtrade import fetch_bilateral_trade
from connectors.imf import fetch_imf_indicator
from connectors.sanctions import fetch_sanctions_snapshot, parse_ofac_sdn_counts
from connectors.worldbank import fetch_worldbank_indicator


class TestPhase2ConnectorsAndLock(unittest.TestCase):
    def setUp(self):
        self._prev_testing = os.environ.get("MERIDIAN_TESTING")
        self._prev_db = os.environ.get("MERIDIAN_DB_PATH")
        os.environ["MERIDIAN_TESTING"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p2_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p2.db")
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
    # 1. SQLite api_cache hit & expiry
    # ------------------------------------------------------------------
    def test_01_api_cache_roundtrip_and_expiry(self):
        cache_set("k1", "worldbank", {"ok": 123}, "https://api.worldbank.org/test", ttl_hours=24, db_path=self.db_path)
        hit = cache_get("k1", db_path=self.db_path)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0]["ok"], 123)

        # Force expire
        conn = db.get_db_connection(self.db_path)
        try:
            conn.execute("UPDATE api_cache SET expires_at = '2020-01-01T00:00:00+00:00' WHERE cache_key = 'k1'")
            conn.commit()
        finally:
            conn.close()
        self.assertIsNone(cache_get("k1", db_path=self.db_path))

    # ------------------------------------------------------------------
    # 2. World Bank v2 & IMF DataMapper Connectors
    # ------------------------------------------------------------------
    def test_02_worldbank_and_imf_connectors(self):
        wb_mock = [
            {"page": 1, "total": 4},
            [
                {"countryiso3code": "IND", "date": "2024", "value": 45.2},
                {"countryiso3code": "IND", "date": "2023", "value": 44.1},
                {"countryiso3code": "EUU", "date": "2024", "value": 92.4},
            ],
        ]
        with patch("connectors.worldbank.fetch_json_cached", return_value=wb_mock):
            res = fetch_worldbank_indicator(["IND", "EUR"], "NE.TRD.GNFS.ZS", db_path=self.db_path)
        self.assertEqual(len(res["facts"]), 2)
        self.assertEqual(res["facts"][0]["metric_value"], "45.2%")
        self.assertEqual(res["facts"][1]["country_iso3"], "EUR")
        self.assertEqual(len(res["series"]), 2)

        imf_mock = {
            "values": {
                "NGDP_RPCH": {
                    "IND": {"2024": 6.8, "2025": 6.5, "2026": 6.5, "2027": 6.4},
                    "USA": {"2024": 2.8, "2025": 2.1, "2026": 2.0},
                }
            }
        }
        with patch("connectors.imf.fetch_json_cached", return_value=imf_mock):
            imf_res = fetch_imf_indicator(["IND", "USA"], "NGDP_RPCH", db_path=self.db_path)
        self.assertEqual(len(imf_res["facts"]), 2)
        self.assertEqual(imf_res["facts"][0]["metric_value"], "6.5%")
        self.assertEqual(imf_res["facts"][0]["period"], "2026")

    # ------------------------------------------------------------------
    # 3. UN Comtrade Bilateral Trade Connector
    # ------------------------------------------------------------------
    def test_03_comtrade_bilateral_trade(self):
        ct_mock = {
            "data": [
                {"period": 2023, "flowCode": "X", "primaryValue": 75_000_000_000},
                {"period": 2023, "flowCode": "M", "primaryValue": 43_200_000_000},
                {"period": 2024, "flowCode": "X", "primaryValue": 78_000_000_000},
                {"period": 2024, "flowCode": "M", "primaryValue": 40_200_000_000},
            ]
        }
        with patch("connectors.comtrade.fetch_json_cached", return_value=ct_mock):
            res = fetch_bilateral_trade("IND", "USA", db_path=self.db_path)
        self.assertEqual(len(res["facts"]), 3)
        self.assertEqual(res["facts"][0]["metric_value"], "$118.2B")
        self.assertEqual(res["series"][0]["points"][-1]["y"], 78.0)

    # ------------------------------------------------------------------
    # 4. Commodities (Pink Sheet XLSX) & FX (Frankfurter ECB)
    # ------------------------------------------------------------------
    def test_04_commodities_pink_sheet_and_fx(self):
        # Build synthetic World Bank Pink Sheet workbook in memory
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Monthly Prices"
        ws.append(["", "Crude oil, Brent", "Natural gas, Europe"])
        ws.append(["", "CRUDE_BRENT", "NGAS_EUR"])
        ws.append(["2026M10", 74.5, 12.1])
        ws.append(["2026M11", 76.2, 13.4])
        buf = io.BytesIO()
        wb.save(buf)

        parsed = parse_pink_sheet_xlsx(buf.getvalue(), ("CRUDE_BRENT", "NGAS_EUR"), months=12)
        self.assertEqual(len(parsed["CRUDE_BRENT"]), 2)
        self.assertEqual(parsed["CRUDE_BRENT"][-1], {"x": "2026-11", "y": 76.2})
        self.assertEqual(parsed["NGAS_EUR"][-1], {"x": "2026-11", "y": 13.4})

        fx_mock = {
            "rates": {
                "2026-10-15": {"INR": 84.10, "EUR": 0.91},
                "2026-10-30": {"INR": 84.25, "EUR": 0.92},
                "2026-11-28": {"INR": 84.50, "EUR": 0.93},
            }
        }
        with patch("connectors.commodities.fetch_json_cached", return_value=fx_mock):
            fx_res = fetch_fx_series(["INR", "EUR"], years=1, db_path=self.db_path)
        self.assertEqual(len(fx_res["facts"]), 2)
        self.assertEqual(fx_res["facts"][0]["metric_value"], "84.50 INR")
        # Downsampled to 2 monthly points (2026-10, 2026-11)
        self.assertEqual(len(fx_res["series"][0]["points"]), 2)

    # ------------------------------------------------------------------
    # 5. Sanctions Connector (OFAC SDN CSV + OpenSanctions Index)
    # ------------------------------------------------------------------
    def test_05_sanctions_connector(self):
        sdn_csv = (
            '1001,"ALPHA SHIPPING LTD","Entity","IRAN","Maritime front"\n'
            '1002,"BETA ENERGY CORP","Entity","RUSSIA-EO14024","Energy firm"\n'
            '1003,"GAMMA BANK","Entity","RUSSIA-EO14024","Financial institution"\n'
        )
        counts = parse_ofac_sdn_counts(sdn_csv, ["IRN", "RUS"])
        self.assertEqual(counts["IRN"], 1)
        self.assertEqual(counts["RUS"], 2)

        with patch("connectors.sanctions.fetch_json_cached", return_value={"target_count": 48210, "updated_at": "2026-12-21T12:00:00"}):
            with patch("connectors.sanctions.cache_get", return_value=({"RUS": 2}, "https://ofac.example")):
                snap = fetch_sanctions_snapshot(["RUS"], db_path=self.db_path)
        self.assertEqual(len(snap["facts"]), 2)
        self.assertEqual(snap["facts"][0]["metric_value"], "48,210")

    # ------------------------------------------------------------------
    # 6. End-to-End Fact & Chart Builder (facts.py)
    # ------------------------------------------------------------------
    def test_06_enrich_dossier_facts_and_charts(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, region, countries_json, event_date, created_at, updated_at)
                VALUES ('us-india-trade-2026', 'US-India Trade Brief', 'trade', 'INDO_PACIFIC', '["IND","USA"]', '2026-12-21', ?, ?)
                """,
                (now, now),
            )
            did = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()

        mock_ct = {
            "facts": [{
                "metric_name": "India–United States Bilateral Goods Trade",
                "metric_value": "$118.2B",
                "raw_value": 118_200_000_000.0,
                "unit": "USD",
                "period": "2024",
                "country_iso3": "IND",
                "dataset_name": "UN Comtrade",
                "source_url": "https://comtradeplus.un.org/",
            }],
            "series": [{"name": "Exports", "points": [{"x": "2024", "y": 78.0}]}],
            "unit": "USD Billions",
            "title": "India–United States Bilateral Merchandise Trade",
            "dataset_name": "UN Comtrade",
            "source_url": "https://comtradeplus.un.org/",
        }
        empty_res = {"facts": [], "series": [], "dataset_name": "Test", "source_url": "https://example.org"}

        with patch("facts.fetch_bilateral_trade", return_value=mock_ct), \
             patch("facts.fetch_worldbank_indicator", return_value=empty_res), \
             patch("facts.fetch_imf_indicator", return_value=empty_res), \
             patch("facts.fetch_fx_series", return_value=empty_res), \
             patch("facts.fetch_bis_policy_rates", return_value=empty_res):
            out = facts.enrich_dossier_facts_and_charts(did, db_path=self.db_path)

        self.assertEqual(out["facts_written"], 1)
        self.assertEqual(out["charts_written"], 1)

        conn = db.get_db_connection(self.db_path)
        try:
            f_rows = conn.execute("SELECT * FROM dossier_facts WHERE dossier_id = ?", (did,)).fetchall()
            c_rows = conn.execute("SELECT * FROM dossier_charts WHERE dossier_id = ?", (did,)).fetchall()
            self.assertEqual(len(f_rows), 1)
            self.assertEqual(f_rows[0]["metric_value"], "$118.2B")
            self.assertEqual(len(c_rows), 1)
            self.assertEqual(c_rows[0]["event_date"], "2026-12-21")
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 7. Zero-Hallucination Number & Verbatim Quote Lock (verifier.py)
    # ------------------------------------------------------------------
    def test_07_number_and_verbatim_quote_lock(self):
        conn = db.get_db_connection(self.db_path)
        try:
            now = db.utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO dossiers (slug, title, pillar, event_date, created_at, updated_at)
                VALUES ('lock-test', 'Lock Test Brief', 'trade', '2026-12-21', ?, ?)
                """,
                (now, now),
            )
            did = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()

        api_facts = [
            {"metric_name": "Bilateral Goods Trade", "metric_value": "$118.2B", "raw_value": 118_240_000_000.0},
            {"metric_name": "India Real GDP Growth", "metric_value": "6.5%", "raw_value": 6.52},
        ]
        source_articles = [
            {
                "title": "US and India Open Bilateral Tariff Talks",
                "summary": "Washington proposed a 15% tariff schedule review effective in 2027.",
                "body_excerpt": "Officials stated: We remain committed to resilient bilateral semiconductor supply chains across the Indo-Pacific.",
                "url": "https://www.wto.org/news/us-india-tariff",
            }
        ]

        candidate_payload = {
            "brief_bullets": [
                "Bilateral goods trade reached $118.2B in 2024 alongside India's 6.5% real GDP growth.",  # VALID (API facts)
                "Washington proposed a 15% tariff schedule review for 2027.",                             # VALID (source text)
                "Tariffs could slash bilateral exports by 42.7% and cost $999B overnight.",               # HALLUCINATED -> STRIP
            ],
            "confirmed": [
                "WTO notice confirms talks covering $118.2B in bilateral trade.",                         # VALID
            ],
            "unverified": [
                "Unconfirmed wire claims a secret 88% surcharge on pharmaceuticals.",                     # HALLUCINATED -> STRIP
            ],
            "quotes": [
                {
                    "quote": "We remain committed to resilient bilateral semiconductor supply chains across the Indo-Pacific.",
                    "speaker": "Trade Official",
                    "source": "WTO News",
                },
                {
                    "quote": "We will immediately abolish all tariffs by Friday morning.",                # INVENTED -> STRIP
                    "speaker": "Fake Official",
                    "source": "Hallucination",
                },
            ],
            "impact_matrix": {
                "immediate": [
                    "0-30 days: Shipping and customs desks monitor the proposed 15% tariff schedule.",    # VALID (horizon label + source 15%)
                    "0-30 days: Spot freight rates spiked 312% in two hours.",                            # HALLUCINATED -> STRIP
                ],
                "medium_term": [
                    "3-12 months: Exposure centers on $118.2B bilateral goods flow.",                     # VALID
                ],
                "structural": [
                    "1-5 years: Semiconductor supply chains diversify across Indo-Pacific hubs.",         # VALID (no invented numbers)
                ],
                "watch_triggers": [
                    {"date": "2027-01-15", "event": "Public comment deadline on 15% tariff review"},      # VALID
                ],
            },
        }

        cleaned, status, stats = verifier.verify_dossier_payload(
            candidate_payload,
            api_facts,
            source_articles,
            dossier_id=did,
            db_path=self.db_path,
        )

        self.assertEqual(status, "stripped_partial")
        self.assertEqual(len(cleaned["brief_bullets"]), 2)
        self.assertEqual(len(cleaned["confirmed"]), 1)
        self.assertEqual(len(cleaned["unverified"]), 0)
        self.assertEqual(len(cleaned["quotes"]), 1)
        self.assertEqual(cleaned["quotes"][0]["url"], "https://www.wto.org/news/us-india-tariff")
        self.assertEqual(len(cleaned["impact_matrix"]["immediate"]), 1)
        self.assertEqual(len(cleaned["impact_matrix"]["medium_term"]), 1)
        self.assertEqual(len(cleaned["impact_matrix"]["structural"]), 1)
        self.assertEqual(stats["quotes_stripped"], 1)
        self.assertEqual(stats["items_stripped"], 3)

        # Verify audit trail persisted in verification_audit
        conn = db.get_db_connection(self.db_path)
        try:
            failed_audits = conn.execute(
                "SELECT check_type, reason FROM verification_audit WHERE dossier_id = ? AND passed = 0",
                (did,),
            ).fetchall()
            self.assertEqual(len(failed_audits), 4)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
