"""
Meridian — Resilient Hugging Face Dataset Snapshot Backup & Restore.

Guardrail #2:
- Remote backup dataset repo MUST be private (`private=True`) to keep
  `watch_subscriptions.destination` strictly private.
- Verifies `PRAGMA integrity_check` before upload and on restore.
- Freshness guard: NEVER overwrites a newer or richer local DB with an older snapshot.
- Shrink guard: NEVER overwrites a populated remote backup with an empty or shrunk DB.
- Atomic swap removes stale `-wal`, `-shm`, and `-journal` sidecars cleanly.
- No-ops gracefully when `HF_TOKEN` or `MERIDIAN_HF_DATASET_REPO` is unset.
"""

import os
import shutil
import sqlite3
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import config as _cfg

DB_SNAPSHOT_NAMES = ("meridian.db", "meridian_prev.db", "meridian_weekly.db")


def _hf_cfg() -> Tuple[str, str]:
    token = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
    repo_id = (os.getenv("MERIDIAN_HF_DATASET_REPO") or "").strip()
    return token, repo_id


def verify_sqlite_integrity(path: str) -> bool:
    if not path or not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    conn = None
    try:
        conn = sqlite3.connect(path, timeout=5.0)
        res = conn.execute("PRAGMA integrity_check;").fetchone()
        return bool(res and str(res[0]).lower() == "ok")
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _meridian_freshness(path: str) -> Dict[str, Any]:
    """Reads row counts and newest timestamps via read-only SQLite URI."""
    out: Dict[str, Any] = {
        "dossiers": 0,
        "articles": 0,
        "facts": 0,
        "watched_urls": 0,
        "latest_ts": "",
    }
    if not path or not os.path.exists(path) or os.path.getsize(path) == 0:
        return out
    conn = None
    try:
        conn = sqlite3.connect(f"file:{os.path.abspath(path)}?mode=ro", uri=True, timeout=5.0)
        tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        for key, tbl in (
            ("dossiers", "dossiers"),
            ("articles", "articles"),
            ("facts", "dossier_facts"),
            ("watched_urls", "watched_urls"),
        ):
            if tbl in tables:
                out[key] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] or 0)
        cands: List[str] = []
        if "dossiers" in tables:
            ts = str(conn.execute("SELECT COALESCE(MAX(updated_at), '') FROM dossiers").fetchone()[0] or "")
            if ts:
                cands.append(ts)
        if "articles" in tables:
            ts = str(conn.execute("SELECT COALESCE(MAX(first_seen_at), '') FROM articles").fetchone()[0] or "")
            if ts:
                cands.append(ts)
        out["latest_ts"] = max(cands) if cands else ""
    except Exception:
        pass
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
    return out


def _has_data(meta: Dict[str, Any]) -> bool:
    return (
        meta.get("dossiers", 0) > 0
        or meta.get("articles", 0) > 0
        or meta.get("watched_urls", 0) > 0
    )


def _is_snapshot_older_than_local(local_meta: Dict[str, Any], snap_meta: Dict[str, Any]) -> Optional[str]:
    """Returns a non-empty refusal reason if `snap_meta` would overwrite a newer/richer local DB."""
    if not _has_data(local_meta):
        return None
    if local_meta["dossiers"] > snap_meta["dossiers"]:
        return (
            f"Refusing to overwrite local DB ({local_meta['dossiers']} dossiers) "
            f"with smaller snapshot ({snap_meta['dossiers']} dossiers)."
        )
    if local_meta["latest_ts"] and snap_meta["latest_ts"] and local_meta["latest_ts"] > snap_meta["latest_ts"]:
        return (
            f"Refusing to overwrite newer local DB (latest={local_meta['latest_ts']}) "
            f"with older snapshot (latest={snap_meta['latest_ts']})."
        )
    if local_meta["dossiers"] == snap_meta["dossiers"] and local_meta["articles"] > snap_meta["articles"]:
        return (
            f"Refusing to overwrite local DB ({local_meta['articles']} articles) "
            f"with snapshot holding fewer articles ({snap_meta['articles']})."
        )
    return None


def _atomic_swap_sqlite(src_snap: str, dest_path: str) -> None:
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    fd, stage_path = tempfile.mkstemp(prefix=".meridian_restore_", dir=dest_dir)
    try:
        with os.fdopen(fd, "wb") as dst_f, open(src_snap, "rb") as src_f:
            shutil.copyfileobj(src_f, dst_f)
            dst_f.flush()
            try:
                os.fsync(dst_f.fileno())
            except OSError:
                pass
        for sidecar in (f"{dest_path}-wal", f"{dest_path}-shm", f"{dest_path}-journal"):
            if os.path.exists(sidecar):
                try:
                    os.remove(sidecar)
                except OSError:
                    pass
        os.replace(stage_path, dest_path)
    finally:
        if os.path.exists(stage_path):
            try:
                os.remove(stage_path)
            except OSError:
                pass


def restore_db_from_hf(
    *,
    only_if_missing: bool = False,
    force: bool = False,
    db_path: str = "",
) -> Dict[str, Any]:
    token, repo_id = _hf_cfg()
    if not token or not repo_id:
        return {"status": "skipped", "reason": "HF_TOKEN or MERIDIAN_HF_DATASET_REPO not set"}
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        return {"status": "skipped", "reason": "huggingface_hub not installed"}

    target = _cfg.get_db_path(db_path)
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    local_valid = os.path.exists(target) and verify_sqlite_integrity(target)
    local_meta = _meridian_freshness(target) if local_valid else _meridian_freshness("")
    if only_if_missing and local_valid and _has_data(local_meta):
        return {"status": "skipped", "reason": "valid populated local database already present"}

    refusal_reasons: List[str] = []
    with tempfile.TemporaryDirectory(prefix="meridian_restore_") as tmpdir:
        for fname in DB_SNAPSHOT_NAMES:
            try:
                snap = hf_hub_download(
                    repo_id=repo_id,
                    filename=fname,
                    repo_type="dataset",
                    token=token,
                    local_dir=tmpdir,
                )
                if not verify_sqlite_integrity(snap):
                    continue
                snap_meta = _meridian_freshness(snap)
                if not _has_data(snap_meta):
                    continue
                if not force and local_valid:
                    reason = _is_snapshot_older_than_local(local_meta, snap_meta)
                    if reason:
                        refusal_reasons.append(f"{fname}: {reason}")
                        continue
                _atomic_swap_sqlite(snap, target)
                return {"status": "ok", "restored": fname, "counts": snap_meta}
            except Exception:
                continue

    if refusal_reasons:
        return {"status": "aborted", "reason": "; ".join(refusal_reasons)}
    return {"status": "notice", "reason": "No valid populated snapshot available to restore."}


def backup_db_to_hf(*, force: bool = False, db_path: str = "") -> Dict[str, Any]:
    token, repo_id = _hf_cfg()
    if not token or not repo_id:
        return {"status": "skipped", "reason": "HF_TOKEN or MERIDIAN_HF_DATASET_REPO not set"}
    target = _cfg.get_db_path(db_path)
    if not os.path.exists(target):
        return {"status": "skipped", "reason": "db not found"}
    try:
        from huggingface_hub import CommitOperationAdd, HfApi, hf_hub_download
    except ImportError:
        return {"status": "skipped", "reason": "huggingface_hub not installed"}

    api = HfApi(token=token)
    try:
        # Guardrail #2: ALWAYS create dataset repo as private=True
        api.create_repo(repo_id=repo_id, repo_type="dataset", private=True, exist_ok=True)
    except Exception:
        pass

    allow_shrink = os.getenv("MERIDIAN_ALLOW_SHRINK", "false").lower() == "true"

    with tempfile.TemporaryDirectory(prefix="meridian_backup_") as tmpdir:
        snap = os.path.join(tmpdir, "meridian.db")
        src = sqlite3.connect(target, timeout=15.0)
        dst = sqlite3.connect(snap)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        if not verify_sqlite_integrity(snap):
            return {"status": "aborted", "reason": "PRAGMA integrity_check failed on snapshot"}

        local_meta = _meridian_freshness(snap)
        if not force and not _has_data(local_meta):
            return {"status": "aborted", "reason": "Refusing to overwrite HF backup with an empty database"}

        pending: List[Tuple[str, str]] = []
        prev_dir = os.path.join(tmpdir, "prev")
        os.makedirs(prev_dir, exist_ok=True)
        try:
            prev_dl = hf_hub_download(
                repo_id=repo_id,
                filename="meridian.db",
                repo_type="dataset",
                token=token,
                local_dir=prev_dir,
            )
            if verify_sqlite_integrity(prev_dl):
                rem_meta = _meridian_freshness(prev_dl)
                if not force and not allow_shrink and _has_data(rem_meta):
                    if rem_meta["dossiers"] >= 4 and local_meta["dossiers"] < int(rem_meta["dossiers"] * 0.5):
                        return {
                            "status": "aborted",
                            "reason": (
                                f"Remote DB has {rem_meta['dossiers']} dossiers vs local "
                                f"{local_meta['dossiers']}; refusing unsafe shrink."
                            ),
                        }
                    if rem_meta["articles"] >= 10 and local_meta["articles"] < int(rem_meta["articles"] * 0.5):
                        return {
                            "status": "aborted",
                            "reason": (
                                f"Remote DB has {rem_meta['articles']} articles vs local "
                                f"{local_meta['articles']}; refusing unsafe shrink."
                            ),
                        }
                if _has_data(rem_meta):
                    pending.append(("meridian_prev.db", prev_dl))
        except Exception:
            pass

        pending.append(("meridian.db", snap))

        marker_dir = os.path.dirname(os.path.abspath(target))
        marker = os.path.join(marker_dir, ".meridian_weekly_backup_ts")
        last_w = 0.0
        if os.path.exists(marker):
            try:
                last_w = float(open(marker, "r", encoding="utf-8").read().strip() or "0")
            except Exception:
                last_w = 0.0
        if (time.time() - last_w) >= 7 * 86400 and _has_data(local_meta):
            pending.append(("meridian_weekly.db", snap))

        ops = [
            CommitOperationAdd(path_in_repo=repo_path, path_or_fileobj=local_path)
            for repo_path, local_path in pending
        ]
        api.create_commit(
            repo_id=repo_id,
            repo_type="dataset",
            operations=ops,
            commit_message="chore(meridian): atomic verified snapshot backup",
        )
        uploaded = [rp for rp, _ in pending]

        if "meridian_weekly.db" in uploaded:
            try:
                with open(marker, "w", encoding="utf-8") as mf:
                    mf.write(str(time.time()))
            except OSError:
                pass

    return {"status": "ok", "uploaded": uploaded, "counts": local_meta}
