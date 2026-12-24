"""Structured JSONL telemetry logger with secret redaction and safe defaults."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Mapping, Optional, Union

from reflex.config import redact_secrets
from reflex.contracts.telemetry import EventSeverity, TelemetryEvent

PathLike = Union[str, Path]


class JsonlEventLogger:
    """Thread-safe append-only JSONL writer for redacted TelemetryEvent records."""

    def __init__(
        self,
        path: PathLike,
        *,
        enabled: bool = True,
        redact: bool = True,
        flush_each: bool = False,
        skip_debug: bool = True,
    ) -> None:
        self.path = Path(path)
        self.enabled = enabled
        self.redact = redact
        self.flush_each = flush_each
        self.skip_debug = skip_debug
        self._lock = threading.Lock()
        self._file: Optional[Any] = None
        self._written_count = 0

    @property
    def written_count(self) -> int:
        with self._lock:
            return self._written_count

    def open(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._file is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._file = self.path.open("a", encoding="utf-8")

    def log_event(self, event: TelemetryEvent) -> None:
        if not self.enabled:
            return
        if self.skip_debug and event.severity == EventSeverity.DEBUG:
            return
        record: Mapping[str, Any] = event.to_dict()
        if self.redact:
            record = redact_secrets(record)
        line = json.dumps(record, separators=(",", ":"), default=str) + "\n"
        with self._lock:
            if self._file is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._file = self.path.open("a", encoding="utf-8")
            self._file.write(line)
            if self.flush_each:
                self._file.flush()
            self._written_count += 1

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.flush()
                self._file.close()
                self._file = None

    def __enter__(self) -> JsonlEventLogger:
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
