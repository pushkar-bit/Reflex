"""Screen capture abstraction with deterministic FakeScreenSource and real MSS adapter."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from typing import Callable, Optional

from reflex.contracts.frames import DisplayGeometry, FrameMetadata, FramePacket, Region
from reflex.contracts.time import monotonic_ns
from reflex.perception.images import RawImage


class CaptureError(RuntimeError):
    """Generic screen capture failure."""


class CapturePermissionError(CaptureError):
    """Raised when macOS Screen Recording permission is denied or unavailable."""


class ScreenSource(ABC):
    """Abstract screen/window frame source run inside an executor thread."""

    @abstractmethod
    def capture(self, screen_revision: int) -> FramePacket:
        """Capture one frame and return it as a FramePacket."""

    def close(self) -> None:
        """Release underlying OS resources."""


class FakeScreenSource(ScreenSource):
    """Deterministic synthetic screen source for tests, fixtures, and dry-run demos."""

    def __init__(
        self,
        width: int = 320,
        height: int = 180,
        display_id: str = "fake-display-0",
        scale_factor: float = 1.0,
        clock_ns: Callable[[], int] = monotonic_ns,
        window_id: str = "win-finder",
        window_title: str = "Project Files",
    ) -> None:
        self.geometry = DisplayGeometry(
            display_id=display_id,
            origin_x=0,
            origin_y=0,
            width=width,
            height=height,
            scale_factor=scale_factor,
            window_id=window_id,
            window_title=window_title,
        )
        self._clock_ns = clock_ns
        self._image = RawImage.solid(width, height, (24, 30, 42))
        self._window_id = window_id
        self._window_title = window_title
        self._counter = 0
        self._inject_error: Optional[Exception] = None

    def set_rect(self, region: Region, rgb: tuple[int, int, int]) -> None:
        self._image = self._image.with_rect(region, rgb)

    def reset_canvas(self, rgb: tuple[int, int, int] = (24, 30, 42)) -> None:
        self._image = RawImage.solid(self.geometry.width, self.geometry.height, rgb)

    def set_active_window(self, window_id: str, window_title: str) -> None:
        self._window_id = window_id
        self._window_title = window_title

    def set_image(self, image: RawImage) -> None:
        self._image = image

    def inject_error(self, error: Optional[Exception]) -> None:
        self._inject_error = error

    def capture(self, screen_revision: int) -> FramePacket:
        if self._inject_error is not None:
            raise self._inject_error
        self._counter += 1
        img = self._image
        content_hash = hashlib.blake2b(img.data, digest_size=8).hexdigest()
        meta = FrameMetadata(
            frame_id=f"fake-{self._counter}",
            screen_revision=screen_revision,
            monotonic_ns=self._clock_ns(),
            geometry=DisplayGeometry(
                display_id=self.geometry.display_id,
                origin_x=self.geometry.origin_x,
                origin_y=self.geometry.origin_y,
                width=img.width,
                height=img.height,
                scale_factor=self.geometry.scale_factor,
                window_id=self._window_id,
                window_title=self._window_title,
            ),
            pixel_format="rgb",
            active_window_id=self._window_id,
            active_window_title=self._window_title,
            content_hash=content_hash,
            overlay_excluded=True,
        )
        return FramePacket(metadata=meta, payload=img)


class MSSScreenSource(ScreenSource):
    """Real MSS-backed desktop capture adapter (requires `mss` package and OS permission)."""

    def __init__(
        self,
        monitor_index: int = 1,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.monitor_index = monitor_index
        self._clock_ns = clock_ns
        self._sct: Optional[object] = None
        self._counter = 0

    def _ensure_client(self) -> object:
        if self._sct is not None:
            return self._sct
        try:
            import mss  # type: ignore[import-untyped]
        except ImportError as exc:
            raise CaptureError(
                "MSS backend requires the optional dependency 'mss' "
                "(install with `pip install -e .[perception]`)."
            ) from exc
        self._sct = mss.mss()
        return self._sct

    def capture(self, screen_revision: int) -> FramePacket:
        sct = self._ensure_client()
        try:
            monitors = getattr(sct, "monitors")
            idx = self.monitor_index if self.monitor_index < len(monitors) else 0
            mon = monitors[idx]
            shot = getattr(sct, "grab")(mon)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).lower()
            if "permission" in msg or "denied" in msg or "screen recording" in msg:
                raise CapturePermissionError(
                    "Screen Recording permission denied. Enable it in "
                    "macOS System Settings -> Privacy & Security -> Screen Recording."
                ) from exc
            raise CaptureError(f"MSS capture failed: {exc}") from exc

        # Convert BGRA bytes from MSS into compact RGB RawImage
        raw_rgb = getattr(shot, "rgb", None)
        width = int(getattr(shot, "width"))
        height = int(getattr(shot, "height"))
        if raw_rgb is None:
            raise CaptureError("MSS screenshot returned no RGB buffer")
        img = RawImage(width=width, height=height, channels=3, data=bytes(raw_rgb))
        self._counter += 1
        meta = FrameMetadata(
            frame_id=f"mss-{self._counter}",
            screen_revision=screen_revision,
            monotonic_ns=self._clock_ns(),
            geometry=DisplayGeometry(
                display_id=f"monitor-{idx}",
                origin_x=int(mon.get("left", 0)),
                origin_y=int(mon.get("top", 0)),
                width=width,
                height=height,
                scale_factor=1.0,
            ),
            pixel_format="rgb",
            content_hash=hashlib.blake2b(img.data[: min(len(img.data), 65536)], digest_size=8).hexdigest(),
            overlay_excluded=False,
        )
        return FramePacket(metadata=meta, payload=img)

    def close(self) -> None:
        if self._sct is not None:
            close_fn = getattr(self._sct, "close", None)
            if callable(close_fn):
                close_fn()
            self._sct = None
