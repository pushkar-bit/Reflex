"""Overlay emergency controls independent of model availability."""

from __future__ import annotations

from typing import Callable, Optional

from reflex.overlay.ghost_cursor import GhostCursorController


class OverlayControls:
    """Minimal pause, resume, stop, and cancel-preview controls for the overlay layer."""

    def __init__(
        self,
        ghost_cursor: GhostCursorController,
        *,
        on_pause: Optional[Callable[[str], None]] = None,
        on_stop: Optional[Callable[[str], None]] = None,
        on_resume: Optional[Callable[[], None]] = None,
    ) -> None:
        self.ghost_cursor = ghost_cursor
        self._on_pause = on_pause
        self._on_stop = on_stop
        self._on_resume = on_resume

    def cancel_preview(self) -> None:
        self.ghost_cursor.cancel_preview()

    def pause(self, reason: str = "overlay_pause") -> None:
        self.ghost_cursor.cancel_preview()
        if self._on_pause is not None:
            self._on_pause(reason)

    def stop(self, reason: str = "overlay_emergency_stop") -> None:
        self.ghost_cursor.cancel_preview()
        if self._on_stop is not None:
            self._on_stop(reason)

    def resume(self) -> None:
        if self._on_resume is not None:
            self._on_resume()
