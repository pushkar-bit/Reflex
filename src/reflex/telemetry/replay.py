"""Opt-in local replay recording and playback with strict privacy defaults (FR-13, SEC-09)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional, Union

from reflex.config import redact_secrets
from reflex.contracts.telemetry import TelemetryEvent

PathLike = Union[str, Path]


class ReplayRecorder:
    """Opt-in JSONL event recorder (raw screenshots and audio excluded by default)."""

    def __init__(
        self,
        recordings_dir: PathLike = "recordings",
        *,
        enabled: bool = False,
        record_raw_media: bool = False,
    ) -> None:
        self.recordings_dir = Path(recordings_dir)
        self.enabled = enabled
        self.record_raw_media = record_raw_media
        self._lock = threading.Lock()
        self._session_id: Optional[str] = None
        self._path: Optional[Path] = None
        self._count = 0

    @property
    def active_session_id(self) -> Optional[str]:
        with self._lock:
            return self._session_id

    @property
    def recorded_count(self) -> int:
        with self._lock:
            return self._count

    def start(self, session_id: Optional[str] = None) -> str:
        with self._lock:
            sid = session_id or f"replay-{int(time.time() * 1000)}"
            self.recordings_dir.mkdir(parents=True, exist_ok=True)
            self._session_id = sid
            self._path = self.recordings_dir / f"{sid}.jsonl"
            self._count = 0
            self.enabled = True
            return sid

    def stop(self) -> Optional[Path]:
        with self._lock:
            self.enabled = False
            path = self._path
            self._session_id = None
            self._path = None
            return path

    def record(self, event: TelemetryEvent) -> bool:
        with self._lock:
            if not self.enabled or self._path is None:
                return False
            data = redact_secrets(event.to_dict())
            # Strip raw media blobs unless explicitly opted in.
            if not self.record_raw_media and isinstance(data.get("payload"), dict):
                data["payload"] = {
                    k: v
                    for k, v in data["payload"].items()
                    if k not in ("raw_image", "raw_audio", "screenshot_b64", "audio_pcm16")
                }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(data, separators=(",", ":"), default=str) + "\n")
            self._count += 1
            return True

    def list_recordings(self) -> list[dict[str, Any]]:
        if not self.recordings_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for p in sorted(self.recordings_dir.glob("*.jsonl"), reverse=True):
            items.append(
                {
                    "session_id": p.stem,
                    "filename": p.name,
                    "size_bytes": p.stat().st_size,
                }
            )
        return items

    def load_recording(self, session_id: str) -> list[dict[str, Any]]:
        safe_id = Path(session_id).name
        target = self.recordings_dir / f"{safe_id}.jsonl"
        if not target.is_file():
            raise FileNotFoundError(f"Recording not found: {safe_id}")
        events: list[dict[str, Any]] = []
        for line in target.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
        return events

    def delete_recording(self, session_id: str) -> bool:
        safe_id = Path(session_id).name
        target = self.recordings_dir / f"{safe_id}.jsonl"
        if not target.is_file():
            return False
        target.unlink()
        return True
