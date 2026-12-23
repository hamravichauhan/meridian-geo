"""
Meridian — Single-Process Non-Blocking Background Worker Queue.

Guardrail #1: `MeridianWorker.start()` returns immediately so FastAPI boots in
deterministic fallback mode and passes `/health` without waiting for RSS harvests,
official API fetches, or Qwen2.5-3B GGUF downloads.
"""

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import clusterer
import config as _cfg
import facts
import harvester
import synthesizer
from db import get_db_connection, init_db, utc_now_iso


class MeridianWorker:
    def __init__(
        self,
        *,
        db_path: str = "",
        interval_seconds: int = 900,
        runtime: Optional[synthesizer.LocalLLMRuntime] = None,
    ) -> None:
        self.db_path = db_path
        self.interval_seconds = max(60, int(interval_seconds))
        self.runtime = runtime or synthesizer.get_llm_runtime()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._last_cycle_at: str = ""
        self._last_cycle_stats: Dict[str, Any] = {}
        self._last_backup_status: Dict[str, Any] = {}
        self._last_error: str = ""
        self._cycles_completed: int = 0

    def start(self, *, run_loop: bool = True) -> None:
        """Starts asynchronous LLM loaders (if enabled) and background job thread immediately."""
        self.runtime.start_background_load()
        try:
            import ai_analyst
            ai_analyst.start_background_preload()
        except Exception:
            pass
        if not run_loop:
            return
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            t = threading.Thread(target=self._loop, name="meridian-worker", daemon=True)
            self._thread = t
            t.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        t = self._thread
        if t and t.is_alive():
            t.join(timeout=timeout)

    def health_snapshot(self) -> Dict[str, Any]:
        ai_snap: Dict[str, Any] = {}
        try:
            import ai_analyst
            ai_snap = ai_analyst.ai_status(self.db_path)
        except Exception:
            ai_snap = {"enabled": False, "state": "unavailable"}
        with self._lock:
            return {
                "worker_running": bool(self._thread and self._thread.is_alive()),
                "cycles_completed": self._cycles_completed,
                "last_cycle_at": self._last_cycle_at,
                "last_cycle_stats": dict(self._last_cycle_stats),
                "last_backup": dict(self._last_backup_status),
                "last_error": self._last_error,
                "llm": self.runtime.status(),
                "zerogpu_ai": ai_snap,
            }

    def run_cycle_once(
        self,
        *,
        skip_harvest: bool = False,
        skip_facts: bool = False,
        max_dossiers_per_cycle: int = 25,
    ) -> Dict[str, Any]:
        """Executes one serialized harvest -> cluster -> enrich -> synthesize -> watch cycle."""
        init_db(self.db_path)
        stats: Dict[str, Any] = {
            "harvest": {},
            "cluster": {},
            "facts_enriched": 0,
            "synthesized": 0,
            "watches_checked": 0,
        }

        if not skip_harvest:
            stats["harvest"] = harvester.harvest_all_feeds(db_path=self.db_path)
            stats["pruned_noise"] = harvester.prune_noise_dossiers(db_path=self.db_path)

        stats["cluster"] = clusterer.cluster_articles_into_dossiers(db_path=self.db_path)

        # Prioritize highest-impact active dossiers that haven't been enriched yet
        conn = get_db_connection(self.db_path)
        try:
            d_rows = conn.execute(
                """
                SELECT d.id, d.impact_score, d.cross_verified_at, COALESCE(d.synthesis_mode, '') AS synthesis_mode
                FROM dossiers d
                LEFT JOIN dossier_facts f ON f.dossier_id = d.id
                WHERE d.status = 'active'
                GROUP BY d.id
                ORDER BY (CASE WHEN COUNT(f.id) = 0 THEN 0 ELSE 1 END) ASC,
                         d.impact_score DESC,
                         d.source_count DESC,
                         d.event_date DESC
                LIMIT ?
                """,
                (max_dossiers_per_cycle,),
            ).fetchall()
        finally:
            conn.close()

        # Pass 1 (Fast-First Parallel): Enrich facts + charts for top dossiers concurrently
        # so the homepage lights up with verified charts & simulators within seconds of boot!
        if not skip_facts and d_rows:
            def _enrich_one(did_val: int) -> int:
                try:
                    f_res = facts.enrich_dossier_facts_and_charts(did_val, db_path=self.db_path)
                    return 1 if f_res.get("facts_written", 0) > 0 else 0
                except Exception:
                    return 0

            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = [pool.submit(_enrich_one, int(r["id"])) for r in d_rows]
                for fut in as_completed(futs):
                    try:
                        stats["facts_enriched"] += int(fut.result() or 0)
                    except Exception:
                        pass

        # Pass 2 (Deep): Synthesize, cross-verify, and run full-text Deep Intelligence Reports.
        # Keep Pass 2 fast/deterministic on Cycle 1 so boot + HF Vault backup complete in <35s.
        stats["cross_verified"] = 0
        stats["deep_analyzed"] = 0
        stats["ai_upgraded"] = 0
        for row in d_rows:
            did = int(row["id"])
            imp = int(row["impact_score"] or 0)
            cv_at = str(row["cross_verified_at"] or "")
            if not skip_harvest and imp >= 55 and not cv_at:
                try:
                    import crossverify
                    cv_res = crossverify.cross_verify_dossier(did, db_path=self.db_path)
                    if cv_res.get("status") == "ok":
                        stats["cross_verified"] += 1
                except Exception:
                    pass
            if str(row["synthesis_mode"] or "") not in ("qwen3-4b", "qwen2.5-3b"):
                s_res = synthesizer.synthesize_dossier(
                    did, db_path=self.db_path, runtime=self.runtime, allow_zerogpu=False
                )
                if s_res.get("status") == "ok":
                    stats["synthesized"] += 1
            if not skip_harvest and imp >= 55 and stats["deep_analyzed"] < 8:
                try:
                    import deep_analysis
                    if deep_analysis.load_deep_analysis(did, db_path=self.db_path) is None:
                        da_res = deep_analysis.generate_deep_analysis(
                            did,
                            fetch_full_text=True,
                            allow_llm=False,
                            db_path=self.db_path,
                        )
                        if da_res.get("status") == "ok":
                            stats["deep_analyzed"] += 1
                except Exception:
                    pass
            # Optional free Telegram Channel broadcast for Impact >= 75 breaking briefs (max 2/cycle anti-spam)
            if not skip_harvest and imp >= 75 and stats.get("telegram_sent", 0) < 2:
                try:
                    import tools
                    if tools.broadcast_breaking_to_telegram(did, db_path=self.db_path):
                        stats["telegram_sent"] = stats.get("telegram_sent", 0) + 1
                except Exception:
                    pass

        # Pass 3 (ZeroGPU AI Upgrade Pass — Cycle 2+):
        # Explicitly upgrades top front-page briefs (impact >= 60) that are still 'deterministic'
        # into Qwen2.5-3B prose + ZeroGPU Deep Analysis (max 4/cycle, protected by split budget).
        if self._cycles_completed >= 1:
            try:
                import ai_analyst
                import deep_analysis
                if ai_analyst.is_zerogpu_ai_enabled():
                    ai_conn = get_db_connection(self.db_path)
                    try:
                        upgrade_rows = ai_conn.execute(
                            """
                            SELECT d.id, d.synthesis_mode, COALESCE(da.analysis_mode, '') AS deep_mode
                            FROM dossiers d
                            LEFT JOIN dossier_deep_analysis da ON da.dossier_id = d.id
                            WHERE d.status = 'active'
                              AND d.impact_score >= 60
                              AND (
                                  COALESCE(d.synthesis_mode, 'deterministic') != 'qwen3-4b'
                                  OR COALESCE(da.analysis_mode, '') != 'zerogpu-deep'
                              )
                            ORDER BY d.impact_score DESC, d.source_count DESC, d.event_date DESC
                            LIMIT 4
                            """
                        ).fetchall()
                    finally:
                        ai_conn.close()

                    for urow in upgrade_rows:
                        udid = int(urow["id"])
                        upgraded_this = False
                        if str(urow["synthesis_mode"] or "") != "qwen3-4b":
                            sr = synthesizer.synthesize_dossier(
                                udid, db_path=self.db_path, runtime=self.runtime, allow_zerogpu=True
                            )
                            if sr.get("synthesis_mode") in ("qwen3-4b", "qwen2.5-3b"):
                                upgraded_this = True
                        if str(urow["deep_mode"] or "") != "zerogpu-deep":
                            dr = deep_analysis.generate_deep_analysis(
                                udid, fetch_full_text=True, allow_llm=True, db_path=self.db_path
                            )
                            if dr.get("analysis_mode") == "zerogpu-deep":
                                upgraded_this = True
                        if upgraded_this:
                            stats["ai_upgraded"] += 1
            except Exception:
                pass

        # Optional Phase 4 URL Watcher hook (seed defaults once when not testing)
        try:
            import os as _os
            import watcher  # type: ignore[import-not-found]
            if _os.getenv("MERIDIAN_TESTING", "").strip() != "1" and hasattr(watcher, "seed_default_watches"):
                watcher.seed_default_watches(db_path=self.db_path)
            if hasattr(watcher, "check_due_watched_urls"):
                w_res = watcher.check_due_watched_urls(db_path=self.db_path, limit=10)
                stats["watches_checked"] = int(w_res.get("checked", 0))
        except ImportError:
            pass
        except Exception:
            pass

        # Phase 5 HF Dataset backup hook (no-ops when unset or testing; records non-sensitive status)
        backup_res: Dict[str, Any] = {}
        try:
            import os as _os
            import hf_sync
            if _os.getenv("MERIDIAN_TESTING", "").strip() != "1":
                backup_res = hf_sync.backup_db_to_hf(db_path=self.db_path)
        except Exception as b_err:
            backup_res = {"status": "error", "reason": str(b_err)[:180]}

        # Phase 29: Refresh live daily macro market pulse (Brent Oil, Gold, USD/INR, US 10Y)
        try:
            import os as _os
            if _os.getenv("MERIDIAN_TESTING", "").strip() != "1" and not skip_harvest:
                import tools
                pulse_tiles = tools.refresh_live_macro_pulse(db_path=self.db_path)
                stats["macro_pulse_tiles"] = len(pulse_tiles)
        except Exception:
            pass

        # Phase 22: Pre-warm top 5 bilateral Compare pairs in SQLite api_cache so visitors never wait
        try:
            import os as _os
            if _os.getenv("MERIDIAN_TESTING", "").strip() != "1" and not skip_harvest and not getattr(self, "_compare_warmed", False):
                import tools
                for pair_a, pair_b in (("IND", "USA"), ("IND", "CHN"), ("USA", "CHN"), ("EUR", "RUS"), ("IND", "EUR")):
                    try:
                        tools.build_country_comparison(pair_a, pair_b, fetch_live=True, db_path=self.db_path)
                    except Exception:
                        pass
                self._compare_warmed = True
        except Exception:
            pass

        with self._lock:
            self._cycles_completed += 1
            self._last_cycle_at = utc_now_iso()
            self._last_cycle_stats = stats
            if backup_res:
                self._last_backup_status = backup_res
            self._last_error = ""
        return stats

    def _loop(self) -> None:
        # Short initial delay so HTTP server binds port immediately on HF Space
        if self._stop_event.wait(timeout=3.0):
            return
        while not self._stop_event.is_set():
            try:
                self.run_cycle_once()
            except Exception as exc:
                with self._lock:
                    self._last_error = str(exc)[:220]
            # After Cycle 1 boots cleanly, run Cycle 2 in 45s (instead of waiting 15m)
            # so ZeroGPU Qwen2.5-3B upgrades top front-page briefs immediately after preload!
            wait_sec = self.interval_seconds
            if self._cycles_completed == 1:
                try:
                    import ai_analyst
                    if ai_analyst.is_zerogpu_ai_enabled():
                        wait_sec = min(45, self.interval_seconds)
                except Exception:
                    pass
            if self._stop_event.wait(timeout=wait_sec):
                break
