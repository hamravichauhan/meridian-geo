"""
Phase 5 Hardening Tests — Security (SSRF, XSS, Rate Limits, CSP),
HF Dataset Backup/Restore with Freshness & Shrink Guards, and
WCAG AA Accessibility & Contrast Verification (Light & Dark Themes).
"""

import os
import re
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import app as app_mod
import config
import db
import hf_sync


def _hex_to_rgb(hx: str):
    hx = hx.lstrip("#")
    return tuple(int(hx[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def _rel_luminance(hx: str) -> float:
    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_to_rgb(hx)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(fg: str, bg: str) -> float:
    l1 = _rel_luminance(fg)
    l2 = _rel_luminance(bg)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


class TestPhase5HardeningAndHFSync(unittest.TestCase):
    def setUp(self):
        self._prev_env = {
            k: os.environ.get(k)
            for k in ("MERIDIAN_TESTING", "MERIDIAN_DB_PATH", "MERIDIAN_DISABLE_WORKER", "HF_TOKEN", "MERIDIAN_HF_DATASET_REPO")
        }
        os.environ["MERIDIAN_TESTING"] = "1"
        os.environ["MERIDIAN_DISABLE_WORKER"] = "1"
        self.tmpdir = tempfile.TemporaryDirectory(prefix="meridian_p5_")
        self.db_path = os.path.join(self.tmpdir.name, "test_meridian_p5.db")
        os.environ["MERIDIAN_DB_PATH"] = self.db_path
        db.init_db(self.db_path)
        app_mod.reset_rate_limits()
        self.client = TestClient(app_mod.app)

    def tearDown(self):
        self.tmpdir.cleanup()
        for k, v in self._prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _insert_dossiers(self, path: str, count: int, updated_at: str):
        conn = sqlite3.connect(path)
        try:
            for i in range(count):
                conn.execute(
                    """
                    INSERT INTO dossiers (slug, title, pillar, event_date, created_at, updated_at)
                    VALUES (?, ?, 'trade', '2026-12-21', ?, ?)
                    """,
                    (f"brief-{i}-{updated_at[:10]}", f"Brief {i}", updated_at, updated_at),
                )
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # 1. Rate Limiting on Public POST Endpoints
    # ------------------------------------------------------------------
    def test_01_watcher_post_rate_limit_enforced(self):
        with patch.object(db, "_ORIG_GETADDRINFO", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            hit_429 = False
            for i in range(config.WATCH_POST_RATE_LIMIT_PER_HOUR + 3):
                r = self.client.post(
                    "/api/v1/watcher/subscribe",
                    json={"url": f"https://example.org/rl-{i}", "channel": "web", "destination": f"u{i}@example.org"},
                )
                if r.status_code == 429:
                    hit_429 = True
                    break
            self.assertTrue(hit_429, "Expected 429 Too Many Requests after exceeding hourly rate limit.")

    # ------------------------------------------------------------------
    # 2. SSRF Matrix on Public Watcher Endpoint
    # ------------------------------------------------------------------
    def test_02_ssrf_matrix_blocked_on_watcher(self):
        ssrf_vectors = [
            "http://127.0.0.1/secret",
            "http://10.1.2.3/internal",
            "http://172.16.0.1/admin",
            "http://192.168.1.1/router",
            "http://100.64.0.5/cgnat",
            "http://[::ffff:127.0.0.1]/v6loop",
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/",
            "https://admin:pass@example.org/notice",
        ]
        for bad_url in ssrf_vectors:
            app_mod.reset_rate_limits()
            res = self.client.post(
                "/api/v1/watcher/subscribe",
                json={"url": bad_url, "channel": "web"},
            )
            self.assertEqual(res.status_code, 400, f"SSRF vector not blocked: {bad_url}")

    # ------------------------------------------------------------------
    # 3. HF Dataset Backup & Restore: Freshness Guard, Shrink Guard & Atomic WAL Cleanup
    # ------------------------------------------------------------------
    def test_03_hf_sync_freshness_shrink_and_atomic_wal_cleanup(self):
        os.environ["HF_TOKEN"] = "hf_fake_token"
        os.environ["MERIDIAN_HF_DATASET_REPO"] = "user/meridian-vault-private"

        # Build older/smaller remote snapshot (2 dossiers, 2026-12-19)
        old_snap = os.path.join(self.tmpdir.name, "remote_old.db")
        db.init_db(old_snap)
        self._insert_dossiers(old_snap, 2, "2026-12-19T00:00:00+00:00")

        # Populate local DB with newer/larger data (5 dossiers, 2026-12-21)
        self._insert_dossiers(self.db_path, 5, "2026-12-21T12:00:00+00:00")

        # 3a. Freshness guard MUST refuse overwriting newer local DB with older remote snapshot
        with patch("huggingface_hub.hf_hub_download", return_value=old_snap):
            res = hf_sync.restore_db_from_hf(only_if_missing=False, force=False, db_path=self.db_path)
        self.assertEqual(res["status"], "aborted")
        self.assertIn("Refusing to overwrite", res["reason"])

        # 3b. Atomic restore onto fresh target cleans stale -wal and -shm sidecars
        target_restore = os.path.join(self.tmpdir.name, "restored_meridian.db")
        with open(f"{target_restore}-wal", "wb") as f_wal:
            f_wal.write(b"stale_wal_bytes")
        with open(f"{target_restore}-shm", "wb") as f_shm:
            f_shm.write(b"stale_shm_bytes")
        with patch("huggingface_hub.hf_hub_download", return_value=old_snap):
            res_ok = hf_sync.restore_db_from_hf(only_if_missing=False, force=False, db_path=target_restore)
        self.assertEqual(res_ok["status"], "ok")
        self.assertFalse(os.path.exists(f"{target_restore}-wal"))
        self.assertFalse(os.path.exists(f"{target_restore}-shm"))
        self.assertTrue(hf_sync.verify_sqlite_integrity(target_restore))

        # 3c. Backup refuses empty DB upload
        empty_db = os.path.join(self.tmpdir.name, "empty_meridian.db")
        db.init_db(empty_db)
        mock_api = MagicMock()
        with patch("huggingface_hub.HfApi", return_value=mock_api):
            res_empty = hf_sync.backup_db_to_hf(db_path=empty_db)
        self.assertEqual(res_empty["status"], "aborted")
        self.assertIn("empty database", res_empty["reason"])
        # Confirm create_repo enforces private=True (Guardrail #2)
        mock_api.create_repo.assert_called_with(
            repo_id="user/meridian-vault-private",
            repo_type="dataset",
            private=True,
            exist_ok=True,
        )

        # 3d. Backup refuses unsafe shrink (local has 1 dossier vs remote 5 dossiers)
        shrunk_db = os.path.join(self.tmpdir.name, "shrunk_meridian.db")
        db.init_db(shrunk_db)
        self._insert_dossiers(shrunk_db, 1, "2026-12-21T15:00:00+00:00")

        big_remote = os.path.join(self.tmpdir.name, "remote_big.db")
        shutil.copy2(self.db_path, big_remote)
        with patch("huggingface_hub.HfApi", return_value=MagicMock()), \
             patch("huggingface_hub.hf_hub_download", return_value=big_remote):
            res_shrink = hf_sync.backup_db_to_hf(db_path=shrunk_db)
        self.assertEqual(res_shrink["status"], "aborted")
        self.assertIn("unsafe shrink", res_shrink["reason"])

    # ------------------------------------------------------------------
    # 4. WCAG AA Accessibility & Contrast Audit (Light & Dark Tokens + Semantic HTML)
    # ------------------------------------------------------------------
    def test_04_wcag_aa_contrast_and_semantic_accessibility(self):
        # Light theme pairs (must be >= 4.5:1 for normal text)
        light_pairs = [
            ("#171916", "#f7f7f4"),  # ink on paper
            ("#171916", "#fdfdfb"),  # ink on white
            ("#4b4e46", "#f7f7f4"),  # muted on paper
            ("#4b4e46", "#fdfdfb"),  # muted on white
            ("#ffffff", "#b8401b"),  # white text on primary accent CTA
            ("#b8401b", "#f7f7f4"),  # accent-text on paper
        ]
        for fg, bg in light_pairs:
            ratio = _contrast_ratio(fg, bg)
            self.assertGreaterEqual(ratio, 4.5, f"Light contrast fail {fg} on {bg}: {ratio:.2f}")

        # Dark theme pairs (must be >= 4.5:1)
        dark_pairs = [
            ("#e8e8e2", "#131412"),  # ink on paper
            ("#e8e8e2", "#1b1d1a"),  # ink on white
            ("#b8bbb2", "#131412"),  # muted on paper
            ("#b8bbb2", "#1b1d1a"),  # muted on white
            ("#ffffff", "#b8401b"),  # white text on primary accent CTA
            ("#f58c6c", "#1b1d1a"),  # accent-text on white
        ]
        for fg, bg in dark_pairs:
            ratio = _contrast_ratio(fg, bg)
            self.assertGreaterEqual(ratio, 4.5, f"Dark contrast fail {fg} on {bg}: {ratio:.2f}")

        # Semantic landmarks across core HTML routes
        for route in ("/", "/watcher", "/methodology"):
            r = self.client.get(route)
            self.assertEqual(r.status_code, 200)
            html = r.text
            self.assertIn('<html lang="en">', html)
            self.assertIn('class="skip-link"', html)
            self.assertIn('<main id="main-content"', html)
            self.assertIn("<h1", html)
            self.assertIn('aria-label="Primary navigation"', html)


if __name__ == "__main__":
    unittest.main()
