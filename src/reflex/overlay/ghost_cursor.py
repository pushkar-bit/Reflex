"""Ghost cursor overlay controller with optional native macOS Swift helper client."""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

from reflex.contracts.frames import Region
from reflex.contracts.telemetry import EventCategory
from reflex.contracts.time import monotonic_ns
from reflex.runtime.event_bus import EventBus


class GhostCursorState(str, Enum):
    HIDDEN = "hidden"
    PROPOSED = "proposed"
    VALIDATING = "validating"
    AWAITING_APPROVAL = "awaiting_approval"
    EXECUTING = "executing"
    PAUSED = "paused"


@dataclass(frozen=True)
class GhostCursorSnapshot:
    state: GhostCursorState
    x: int
    y: int
    label: str
    target_region: Optional[Region]
    request_id: Optional[str]
    updated_monotonic_ns: int
    exclude_from_capture: bool
    preview_delay_ms: int

    def overlay_exclusion_region(self) -> Optional[Region]:
        """Fallback bounding box for change detection when OS capture exclusion is unavailable."""
        if self.state == GhostCursorState.HIDDEN or self.exclude_from_capture:
            return None
        if self.target_region is not None:
            return self.target_region
        return Region(x=max(0, self.x - 16), y=max(0, self.y - 16), width=220, height=72)

    def to_dict(self) -> dict[str, object]:
        return {
            "state": self.state.value,
            "x": self.x,
            "y": self.y,
            "label": self.label,
            "target_region": None if self.target_region is None else self.target_region.to_dict(),
            "request_id": self.request_id,
            "updated_monotonic_ns": self.updated_monotonic_ns,
            "exclude_from_capture": self.exclude_from_capture,
            "preview_delay_ms": self.preview_delay_ms,
        }


class NativeSwiftOverlayClient:
    """Drives the compiled macOS AppKit ghost_cursor_helper binary over stdin JSON lines."""

    def __init__(self, binary_path: Path) -> None:
        self.binary_path = binary_path
        self._proc: Optional[subprocess.Popen[str]] = None

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        if not self.binary_path.is_file():
            raise FileNotFoundError(
                f"Native overlay binary not found at {self.binary_path}. "
                "Compile src/reflex/overlay/native/ghost_cursor_helper.swift with swiftc."
            )
        self._proc = subprocess.Popen(
            [str(self.binary_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )

    def send(self, payload: dict[str, object]) -> None:
        if self._proc is None or self._proc.stdin is None or self._proc.poll() is not None:
            return
        self._proc.stdin.write(json.dumps(payload) + "\n")
        self._proc.stdin.flush()

    def close(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            try:
                self.send({"command": "quit"})
                self._proc.wait(timeout=1.0)
            except Exception:
                self._proc.kill()
            finally:
                self._proc = None


class GhostCursorController:
    """Tracks ghost cursor state, concise observable labels, and preview cancellation."""

    def __init__(
        self,
        *,
        event_bus: Optional[EventBus] = None,
        native_client: Optional[NativeSwiftOverlayClient] = None,
        exclude_from_capture: bool = True,
        preview_delay_ms: int = 150,
    ) -> None:
        self.event_bus = event_bus
        self.native_client = native_client
        self.exclude_from_capture = exclude_from_capture
        self.preview_delay_ms = max(0, preview_delay_ms)
        self._lock = threading.Lock()
        self._snapshot = GhostCursorSnapshot(
            state=GhostCursorState.HIDDEN,
            x=0,
            y=0,
            label="",
            target_region=None,
            request_id=None,
            updated_monotonic_ns=monotonic_ns(),
            exclude_from_capture=exclude_from_capture,
            preview_delay_ms=self.preview_delay_ms,
        )
        self._cancelled_request_ids: set[str] = set()

    @property
    def snapshot(self) -> GhostCursorSnapshot:
        with self._lock:
            return self._snapshot

    def show(
        self,
        *,
        x: int,
        y: int,
        label: str,
        state: GhostCursorState = GhostCursorState.PROPOSED,
        target_region: Optional[Region] = None,
        request_id: Optional[str] = None,
    ) -> GhostCursorSnapshot:
        # Keep labels concise and observable (no private reasoning traces).
        clean_label = " ".join(label.strip().split())[:64]
        with self._lock:
            self._snapshot = GhostCursorSnapshot(
                state=state,
                x=x,
                y=y,
                label=clean_label,
                target_region=target_region,
                request_id=request_id,
                updated_monotonic_ns=monotonic_ns(),
                exclude_from_capture=self.exclude_from_capture,
                preview_delay_ms=self.preview_delay_ms,
            )
            snap = self._snapshot
        if self.native_client is not None:
            self.native_client.send(
                {
                    "command": "update",
                    "x": snap.x,
                    "y": snap.y,
                    "width": snap.target_region.width if snap.target_region else 0,
                    "height": snap.target_region.height if snap.target_region else 0,
                    "label": snap.label,
                    "state": snap.state.value,
                }
            )
        if self.event_bus is not None:
            self.event_bus.emit(
                "ghost_cursor_updated",
                EventCategory.SYSTEM,
                request_id=request_id,
                payload=snap.to_dict(),
            )
        return snap

    def cancel_preview(self, request_id: Optional[str] = None) -> None:
        with self._lock:
            rid = request_id or self._snapshot.request_id
            if rid:
                self._cancelled_request_ids.add(rid)
        self.hide()

    def is_preview_cancelled(self, request_id: str) -> bool:
        with self._lock:
            return request_id in self._cancelled_request_ids

    def hide(self) -> GhostCursorSnapshot:
        with self._lock:
            self._snapshot = GhostCursorSnapshot(
                state=GhostCursorState.HIDDEN,
                x=self._snapshot.x,
                y=self._snapshot.y,
                label="",
                target_region=None,
                request_id=None,
                updated_monotonic_ns=monotonic_ns(),
                exclude_from_capture=self.exclude_from_capture,
                preview_delay_ms=self.preview_delay_ms,
            )
            snap = self._snapshot
        if self.native_client is not None:
            self.native_client.send({"command": "hide"})
        if self.event_bus is not None:
            self.event_bus.emit(
                "ghost_cursor_updated",
                EventCategory.SYSTEM,
                payload=snap.to_dict(),
            )
        return snap

    def exclusion_regions(self) -> tuple[Region, ...]:
        region = self.snapshot.overlay_exclusion_region()
        return () if region is None else (region,)
