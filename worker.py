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
        """Starts asynchronous LLM loader (if enabled) and background job thread immediately."""
        self.runtime.start_background_load()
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
        with self._lock:
            return {
                "worker_running": bool(self._thread and self._thread.is_alive()),
                "cycles_completed": self._cycles_completed,
                "last_cycle_at": self._last_cycle_at,
                "last_cycle_stats": dict(self._last_cycle_stats),
                "last_backup": dict(self._last_backup_status),
                "last_error": self._last_error,
                "llm": self.runtime.status(),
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
                SELECT d.id, d.impact_score, d.cross_verified_at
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

        # Pass 2 (Deep): Synthesize, cross-verify, and run full-text Deep Intelligence Reports
        # On Cycle 1 (boot), keep ZeroGPU off in the background loop so Cycle 1 finishes in <35s
        # and immediately persists meridian.db to HF Vault + seeds default watches.
        allow_bg_llm = self._cycles_completed >= 1
        stats["cross_verified"] = 0
        stats["deep_analyzed"] = 0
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
            s_res = synthesizer.synthesize_dossier(
                did, db_path=self.db_path, runtime=self.runtime, allow_zerogpu=allow_bg_llm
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
                            allow_llm=allow_bg_llm,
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
            if self._stop_event.wait(timeout=self.interval_seconds):
                break
