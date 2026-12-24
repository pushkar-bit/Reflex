"""SQLite storage with schema versioning, migrations, secret redaction, and corruption recovery."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Optional, Union

from reflex.config import redact_secrets

PathLike = Union[str, Path]

CURRENT_SCHEMA_VERSION = 1

_MIGRATION_V1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    task_id TEXT PRIMARY KEY,
    schema_version INTEGER NOT NULL,
    status TEXT NOT NULL,
    intent_revision INTEGER NOT NULL,
    updated_monotonic_ns INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recipes (
    recipe_id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    approved INTEGER NOT NULL DEFAULT 0,
    schema_version INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS action_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    event_type TEXT NOT NULL,
    monotonic_ns INTEGER NOT NULL,
    reversible INTEGER NOT NULL DEFAULT 0,
    undo_label TEXT,
    payload_json TEXT NOT NULL
);
"""


class ReflexDatabase:
    """Thread-safe local SQLite store handling migrations and corrupt-file recovery."""

    def __init__(self, path: PathLike, *, redact: bool = True) -> None:
        self.path = Path(path)
        self.redact = redact
        self._lock = threading.RLock()
        self.recovered_from_corruption = False
        self._conn: Optional[sqlite3.Connection] = None
        self.open()

    def open(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            try:
                conn = sqlite3.connect(str(self.path), check_same_thread=False)
                conn.row_factory = sqlite3.Row
                check = conn.execute("PRAGMA integrity_check").fetchone()
                if check is None or str(check[0]).lower() != "ok":
                    raise sqlite3.DatabaseError(f"Integrity check failed: {check}")
                self._apply_migrations(conn)
                self._conn = conn
            except sqlite3.DatabaseError:
                self._handle_corruption()
                conn = sqlite3.connect(str(self.path), check_same_thread=False)
                conn.row_factory = sqlite3.Row
                self._apply_migrations(conn)
                self._conn = conn
                self.recovered_from_corruption = True

    def _handle_corruption(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self.path.exists():
            backup = self.path.with_suffix(f"{self.path.suffix}.corrupt.{int(time.time())}")
            shutil.move(str(self.path), str(backup))

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at INTEGER NOT NULL)"
        )
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        current = int(row[0]) if row and row[0] is not None else 0
        if current < 1:
            conn.executescript(_MIGRATION_V1)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (1, int(time.time())),
            )
            conn.commit()

    def schema_version(self) -> int:
        with self._lock:
            assert self._conn is not None
            row = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            return int(row[0]) if row and row[0] is not None else 0

    def dump_json(self, data: Any) -> str:
        safe = redact_secrets(data) if self.redact else data
        return json.dumps(safe, separators=(",", ":"), default=str)

    @property
    def connection(self) -> sqlite3.Connection:
        assert self._conn is not None
        return self._conn

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
