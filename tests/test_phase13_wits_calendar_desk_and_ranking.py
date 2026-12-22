"""
Meridian — Phase 13 Tests:
  - World Bank WITS SDMX 5-year bilateral trade parser + trade balance calculation
  - Noise filter blocks corporate M&A and local bank employee enforcement orders
  - Impact scorer caps routine minor-country renewals below major maritime/energy crises
  - /calendar, /api/v1/calendar, /desk, Save Brief bookmark, Cmd+K palette, upgraded /compare
"""

import json
import os
import tempfile
import unittest
from unittest.mock import patch

os.environ["MERIDIAN_TESTING"] = "1"

import db
import harvester
import impact
import tools
from connectors import comtrade


class TestPhase13WitsCalendarDeskAndRanking(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "phase13.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_01_wits_sdmx_5y_bilateral_trade_and_balance(self):
        wits_payload = {
            "structure": {
                "dimensions": {
                    "series": [
                        {"id": "FREQ", "values": [{"id": "A"}]},
                        {"id": "REPORTER", "values": [{"id": "IND"}]},
                        {"id": "PARTNER", "values": [{"id": "USA"}]},
                        {"id": "PRODUCTCODE", "values": [{"id": "Total"}]},
                        {"id": "INDICATOR", "values": [{"id": "MPRT-TRD-VL"}, {"id": "XPRT-TRD-VL"}]},
                    ],
                    "observation": [
                        {"id": "TIME_PERIOD", "values": [{"id": "2021"}, {"id": "2022"}, {"id": "2023"}]}
                    ],
                }
            },
            "dataSets": [
                {
                    "series": {
                        "0:0:0:0:0": {"observations": {"0": [41386816.0, 0], "1": [51772470.0, 0], "2": [42116442.0, 0]}},
                        "0:0:0:0:1": {"observations": {"0": [71510497.0, 0], "1": [80230193.0, 0], "2": [75805285.0, 0]}},
                    }
                }
            ],
        }
        with patch("connectors.comtrade.fetch_json_cached", return_value=wits_payload):
            res = comtrade.fetch_bilateral_trade("IND", "USA", db_path=self.db_path)

        self.assertEqual(res["dataset_name"], "World Bank WITS")
        self.assertEqual(res["latest_period"], "2023")
        self.assertEqual(len(res["facts"]), 3)
        self.assertEqual(res["facts"][0]["metric_value"], "$117.9B")
        self.assertEqual(res["balance_label"], "India Surplus")
        self.assertTrue(res["balance_value"].startswith("+$33."))
        self.assertEqual(len(res["series"][0]["points"]), 3)
        self.assertAlmostEqual(res["series"][0]["points"][-1]["y"], 75.81, places=1)

    def test_02_noise_filter_and_impact_recalibration(self):
        # Corporate M&A and individual bank clerk actions dropped
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("Commission approves Boston Scientific's acquisition of Penumbra, subject to conditions")))
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("Federal Reserve Board issues enforcement action with former employee of Heritage State Bank")))

        # Routine non-G20 EU renewal capped below live Gulf shipping attacks
        guat_d = {"title": "Guatemala: Council upholds restrictive measures for another year", "countries_json": '["EUR"]', "source_count": 2}
        guat_a = [{"title": guat_d["title"], "summary": "EU Council extends restrictive measures.", "source_name": "EU Council Press", "source_tier": 1, "region": "EU"}]
        r_guat = impact.compute_dossier_impact(guat_d, guat_a)

        gulf_d = {"title": "Three More Ships Attacked as Gulf Shipping Security Crisis Deepens", "countries_json": '["IRN","USA"]', "source_count": 3}
        gulf_a = [
            {"title": gulf_d["title"], "summary": "Commercial vessels hit in Persian Gulf shipping corridor.", "source_name": "gCaptain Maritime", "source_tier": 2, "region": "GLOBAL"},
            {"title": "US Navy responds to Gulf tanker alerts", "summary": "Shipping security crisis expands.", "source_name": "BBC World", "source_tier": 2, "region": "EU"},
            {"title": "India refiners monitor Gulf crude shipments", "summary": "Energy supply alert.", "source_name": "The Hindu", "source_tier": 2, "region": "INDO_PACIFIC"},
        ]
        r_gulf = impact.compute_dossier_impact(gulf_d, gulf_a)

        self.assertLessEqual(r_guat["impact_score"], 52)
        self.assertGreater(r_gulf["impact_score"], r_guat["impact_score"])

    def test_03_calendar_desk_cmd_palette_and_compare_ui(self):
        from fastapi.testclient import TestClient
        import app as meridian_app

        now = db.utc_now_iso()
        conn = db.get_db_connection(self.db_path)
        try:
            conn.execute(
                """
                INSERT INTO dossiers (
                    slug, title, pillar, region, countries_json, event_date, status,
                    brief_bullets_json, impact_matrix_json, source_count, impact_score,
                    created_at, updated_at
                ) VALUES (?, ?, 'trade', 'INDO_PACIFIC', ?, '2026-12-21', 'active', ?, ?, 3, 76, ?, ?)
                """,
                (
                    "us-india-tariff-review-2026",
                    "US and India Set January 2027 Tariff Review Deadline",
                    json.dumps(["IND", "USA"]),
                    json.dumps(["Trade ministries set a formal tariff review date."]),
                    json.dumps({
                        "watch_triggers": [
                            {"date": "2027-01-15", "event": "USTR tariff comment deadline", "url": "https://ustr.gov/notices"}
                        ]
                    }),
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        client = TestClient(meridian_app.app)

        # /calendar & /api/v1/calendar
        cal = client.get("/calendar")
        self.assertEqual(cal.status_code, 200)
        self.assertIn("Upcoming Geopolitical Calendar", cal.text)
        self.assertIn("2027-01-15", cal.text)
        self.assertIn("USTR tariff comment deadline", cal.text)
        self.assertGreaterEqual(len(client.get("/api/v1/calendar").json()["events"]), 1)

        # /desk & Cmd+K palette & Save Brief button
        desk = client.get("/desk")
        self.assertEqual(desk.status_code, 200)
        self.assertIn("My Desk", desk.text)
        self.assertIn("Pinned Countries Watchlist", desk.text)
        self.assertIn('id="cmdOverlay"', desk.text)

        br = client.get("/brief/us-india-tariff-review-2026")
        self.assertEqual(br.status_code, 200)
        self.assertIn('id="saveBriefBtn"', br.text)

        # /compare swap button & auto-submit form
        cmp_p = client.get("/compare?a=IND&b=USA")
        self.assertEqual(cmp_p.status_code, 200)
        self.assertIn('id="compareForm"', cmp_p.text)
        self.assertIn("/compare/united-states-vs-india", cmp_p.text)

    def test_04_natural_earth_geojson_signal_filter_and_decluttered_nav(self):
        from fastapi.testclient import TestClient
        import app as meridian_app

        # 1. Bundled Natural Earth 110m vector world map present & valid
        geo_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "world_110m.json")
        self.assertTrue(os.path.exists(geo_path))
        with open(geo_path, "r", encoding="utf-8") as fp:
            geo = json.load(fp)
        isos = {f["id"] for f in geo.get("features", [])}
        self.assertGreaterEqual(len(isos), 170)
        for req_iso in ("IND", "USA", "CHN", "RUS", "IRN", "UKR", "GBR", "DEU", "BRA", "JPN", "AUS"):
            self.assertIn(req_iso, isos)

        # Verify India Point-of-View borders: full Jammu & Kashmir + Ladakh inside IND, not PAK
        def _collect_pts(coords, acc):
            if isinstance(coords, list) and coords and isinstance(coords[0], (int, float)):
                acc.append(coords)
            elif isinstance(coords, list):
                for item in coords:
                    _collect_pts(item, acc)

        ind_pts, pak_pts = [], []
        for ft in geo["features"]:
            if ft["id"] == "IND":
                _collect_pts(ft["coordinates"], ind_pts)
            elif ft["id"] == "PAK":
                _collect_pts(ft["coordinates"], pak_pts)
        self.assertGreaterEqual(max(p[1] for p in ind_pts), 36.8)
        self.assertLess(max(p[0] for p in pak_pts if p[1] >= 33.0), 75.0)

        # 2. Final signal noise filter blocks fishing quotas & domestic bank holding approvals
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("EU and United Kingdom agree 2027 fishing opportunities worth more than 1.55 billion")))
        self.assertTrue(bool(harvester._NOISE_TITLE_RE.search("Federal Reserve Board announces approval of application by First Bancorp")))

        # 3. Decluttered nav & real map UI & trust masthead
        client = TestClient(meridian_app.app)
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("trust-masthead", home.text)
        self.assertNotIn('href="/calendar" class="nav-link', home.text)
        self.assertNotIn('href="/desk" class="btn', home.text)

        mp = client.get("/map")
        self.assertEqual(mp.status_code, 200)
        self.assertIn("/static/world_110m.json", mp.text)
        self.assertIn('id="mapZoomIn"', mp.text)


if __name__ == "__main__":
    unittest.main()
