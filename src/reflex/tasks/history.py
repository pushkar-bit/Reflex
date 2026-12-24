"""Persistent action history timeline with honest undo metadata (FR-12)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from reflex.contracts.time import monotonic_ns
from reflex.tasks.storage import ReflexDatabase


@dataclass(frozen=True)
class HistoryEntry:
    entry_id: int
    task_id: Optional[str]
    event_type: str
    monotonic_ns: int
    reversible: bool
    undo_label: Optional[str]
    payload: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.entry_id,
            "task_id": self.task_id,
            "event_type": self.event_type,
            "monotonic_ns": self.monotonic_ns,
            "reversible": self.reversible,
            "undo_label": self.undo_label,
            "payload": dict(self.payload),
        }


class ActionHistoryStore:
    """Stores timeline entries in SQLite, marking irreversible actions honestly."""

    def __init__(self, db: ReflexDatabase) -> None:
        self.db = db

    def record(
        self,
        event_type: str,
        payload: Mapping[str, Any],
        *,
        task_id: Optional[str] = None,
        reversible: bool = False,
        undo_label: Optional[str] = None,
        event_monotonic_ns: Optional[int] = None,
    ) -> int:
        ts = monotonic_ns() if event_monotonic_ns is None else event_monotonic_ns
        raw = self.db.dump_json(dict(payload))
        with self.db.lock:
            cur = self.db.connection.execute(
                """
                INSERT INTO action_history (task_id, event_type, monotonic_ns, reversible, undo_label, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    event_type,
                    ts,
                    1 if reversible else 0,
                    undo_label if reversible else None,
                    raw,
                ),
            )
            self.db.connection.commit()
            return int(cur.lastrowid or 0)

    def recent(self, limit: int = 100) -> list[HistoryEntry]:
        with self.db.lock:
            rows = self.db.connection.execute(
                "SELECT * FROM action_history ORDER BY id DESC LIMIT ?", (max(1, limit),)
            ).fetchall()
        return [
            HistoryEntry(
                entry_id=int(r["id"]),
                task_id=r["task_id"],
                event_type=str(r["event_type"]),
                monotonic_ns=int(r["monotonic_ns"]),
                reversible=bool(r["reversible"]),
                undo_label=r["undo_label"],
                payload=json.loads(str(r["payload_json"])),
            )
            for r in reversed(rows)
        ]

    def clear(self) -> None:
        with self.db.lock:
            self.db.connection.execute("DELETE FROM action_history")
            self.db.connection.commit()
