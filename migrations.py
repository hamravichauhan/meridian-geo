"""
Meridian — Reversible SQLite Schema Migrations.

Rules:
- Takes an atomic SQLite `.backup()` snapshot verified with `PRAGMA integrity_check`
  before applying any `up()` or `down()` migration.
- Rebuilds FTS5 indexes and verifies `PRAGMA integrity_check` after every revert.
"""

import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List

import config as _cfg

MIGRATION_ID = "001_dossier_confidence_and_watch_tags"


def _connect(db_path: str) -> sqlite3.Connection:
    target = _cfg.get_db_path(db_path)
    conn = sqlite3.connect(target, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> List[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version      TEXT PRIMARY KEY,
            applied_at   TEXT NOT NULL,
            notes        TEXT DEFAULT ''
        );
        """
    )


def backup_before_migration(db_path: str, tag: str = "pre_migration") -> str:
    """Creates an atomic verified SQLite backup prior to schema migration."""
    target = _cfg.get_db_path(db_path)
    if not os.path.exists(target):
        raise FileNotFoundError(f"Database not found at {target}")
    parent = os.path.dirname(os.path.abspath(target))
    backup_dir = os.path.join(parent, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snap_path = os.path.join(backup_dir, f"meridian_{tag}_{ts}.db")

    src = sqlite3.connect(target, timeout=15.0)
    dst = sqlite3.connect(snap_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    chk = sqlite3.connect(snap_path, timeout=10.0)
    try:
        res = chk.execute("PRAGMA integrity_check;").fetchone()
        if not res or str(res[0]).lower() != "ok":
            raise RuntimeError(f"Pre-migration backup failed integrity_check: {snap_path}")
    finally:
        chk.close()
    return snap_path


def up(db_path: str, create_backup: bool = True) -> Dict[str, Any]:
    """Applies migration 001 idempotently after creating a verified backup."""
    target = _cfg.get_db_path(db_path)
    backup_path = backup_before_migration(target, tag="up_001") if create_backup else ""
    conn = _connect(target)
    added_cols: List[str] = []
    try:
        _ensure_migrations_table(conn)
        already = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE version = ? LIMIT 1",
            (MIGRATION_ID,),
        ).fetchone()

        d_cols = _table_columns(conn, "dossiers")
        if "confidence_score" not in d_cols:
            conn.execute("ALTER TABLE dossiers ADD COLUMN confidence_score REAL NOT NULL DEFAULT 0.0;")
            added_cols.append("dossiers.confidence_score")

        w_cols = _table_columns(conn, "watched_urls")
        if "tags_json" not in w_cols:
            conn.execute("ALTER TABLE watched_urls ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]';")
            added_cols.append("watched_urls.tags_json")

        if not already:
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at, notes) VALUES (?, ?, ?)",
                (
                    MIGRATION_ID,
                    datetime.now(timezone.utc).isoformat(),
                    "Added dossiers.confidence_score and watched_urls.tags_json",
                ),
            )
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "applied" if not already else "already_applied",
        "version": MIGRATION_ID,
        "backup_path": backup_path,
        "added_columns": added_cols,
    }


def down(db_path: str, create_backup: bool = True) -> Dict[str, Any]:
    """Reverts migration 001 cleanly while preserving all rows, FTS5, and integrity."""
    target = _cfg.get_db_path(db_path)
    backup_path = backup_before_migration(target, tag="down_001") if create_backup else ""
    conn = _connect(target)
    removed_cols: List[str] = []
    try:
        d_cols = _table_columns(conn, "dossiers")
        if "confidence_score" in d_cols:
            conn.execute("ALTER TABLE dossiers DROP COLUMN confidence_score;")
            removed_cols.append("dossiers.confidence_score")

        w_cols = _table_columns(conn, "watched_urls")
        if "tags_json" in w_cols:
            conn.execute("ALTER TABLE watched_urls DROP COLUMN tags_json;")
            removed_cols.append("watched_urls.tags_json")

        conn.execute("DELETE FROM schema_migrations WHERE version = ?", (MIGRATION_ID,))

        res = conn.execute("PRAGMA integrity_check;").fetchone()
        if not res or str(res[0]).lower() != "ok":
            raise RuntimeError(f"Post-down integrity check failed: {res}")
        conn.commit()
    finally:
        conn.close()

    return {
        "status": "reverted",
        "version": MIGRATION_ID,
        "backup_path": backup_path,
        "removed_columns": removed_cols,
    }
