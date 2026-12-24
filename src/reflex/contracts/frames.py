"""Typed contracts for screen geometry, captured frames, and visual change events."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Tuple


@dataclass(frozen=True)
class Region:
    """Axis-aligned screen region in logical display coordinates."""

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError(
                f"Region width and height must be positive, got {self.width}x{self.height}"
            )

    def contains(self, px: int, py: int) -> bool:
        """Return True if point (px, py) lies inside this region (half-open)."""
        return self.x <= px < self.x + self.width and self.y <= py < self.y + self.height

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Region:
        return cls(
            x=int(data["x"]),
            y=int(data["y"]),
            width=int(data["width"]),
            height=int(data["height"]),
        )


@dataclass(frozen=True)
class DisplayGeometry:
    """Physical/logical geometry and scaling metadata for a captured display or window."""

    display_id: str
    origin_x: int
    origin_y: int
    width: int
    height: int
    scale_factor: float = 1.0
    window_id: Optional[str] = None
    window_title: Optional[str] = None

    def __post_init__(self) -> None:
        if not self.display_id:
            raise ValueError("display_id must be non-empty")
        if self.width <= 0 or self.height <= 0:
            raise ValueError(
                f"Display width and height must be positive, got {self.width}x{self.height}"
            )
        if self.scale_factor <= 0:
            raise ValueError(f"scale_factor must be positive, got {self.scale_factor}")

    def contains(self, x: int, y: int) -> bool:
        """Check whether logical coordinates (x, y) are within display bounds."""
        return (
            self.origin_x <= x < self.origin_x + self.width
            and self.origin_y <= y < self.origin_y + self.height
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "display_id": self.display_id,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "width": self.width,
            "height": self.height,
            "scale_factor": self.scale_factor,
            "window_id": self.window_id,
            "window_title": self.window_title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DisplayGeometry:
        return cls(
            display_id=str(data["display_id"]),
            origin_x=int(data["origin_x"]),
            origin_y=int(data["origin_y"]),
            width=int(data["width"]),
            height=int(data["height"]),
            scale_factor=float(data.get("scale_factor", 1.0)),
            window_id=data.get("window_id"),
            window_title=data.get("window_title"),
        )


@dataclass(frozen=True)
class FrameMetadata:
    """Lightweight serializable metadata for a captured frame (excludes raw pixels)."""

    frame_id: str
    screen_revision: int
    monotonic_ns: int
    geometry: DisplayGeometry
    pixel_format: str = "bgra"
    active_window_id: Optional[str] = None
    active_window_title: Optional[str] = None
    content_hash: Optional[str] = None
    overlay_excluded: bool = False

    def __post_init__(self) -> None:
        if not self.frame_id:
            raise ValueError("frame_id must be non-empty")
        if self.screen_revision < 0:
            raise ValueError(f"screen_revision must be >= 0, got {self.screen_revision}")
        if self.monotonic_ns < 0:
            raise ValueError(f"monotonic_ns must be >= 0, got {self.monotonic_ns}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "screen_revision": self.screen_revision,
            "monotonic_ns": self.monotonic_ns,
            "geometry": self.geometry.to_dict(),
            "pixel_format": self.pixel_format,
            "active_window_id": self.active_window_id,
            "active_window_title": self.active_window_title,
            "content_hash": self.content_hash,
            "overlay_excluded": self.overlay_excluded,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrameMetadata:
        return cls(
            frame_id=str(data["frame_id"]),
            screen_revision=int(data["screen_revision"]),
            monotonic_ns=int(data["monotonic_ns"]),
            geometry=DisplayGeometry.from_dict(data["geometry"]),
            pixel_format=str(data.get("pixel_format", "bgra")),
            active_window_id=data.get("active_window_id"),
            active_window_title=data.get("active_window_title"),
            content_hash=data.get("content_hash"),
            overlay_excluded=bool(data.get("overlay_excluded", False)),
        )


@dataclass(frozen=True)
class FramePacket:
    """In-memory frame carrier pairing metadata with an optional raw payload."""

    metadata: FrameMetadata
    payload: Any = field(default=None, repr=False)


@dataclass(frozen=True)
class ChangeEvent:
    """Meaningful visual change emitted by local change detection."""

    frame_id: str
    previous_revision: int
    screen_revision: int
    monotonic_ns: int
    diff_score: float
    changed_regions: Tuple[Region, ...] = ()
    active_window_changed: bool = False
    coalesced_frame_count: int = 1

    def __post_init__(self) -> None:
        if self.previous_revision < 0 or self.screen_revision < self.previous_revision:
            raise ValueError(
                "Invalid revision progression: "
                f"{self.previous_revision} -> {self.screen_revision}"
            )
        if not (0.0 <= self.diff_score <= 1.0):
            raise ValueError(f"diff_score must be in [0.0, 1.0], got {self.diff_score}")
        if self.coalesced_frame_count < 1:
            raise ValueError(
                f"coalesced_frame_count must be >= 1, got {self.coalesced_frame_count}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "previous_revision": self.previous_revision,
            "screen_revision": self.screen_revision,
            "monotonic_ns": self.monotonic_ns,
            "diff_score": self.diff_score,
            "changed_regions": [r.to_dict() for r in self.changed_regions],
            "active_window_changed": self.active_window_changed,
            "coalesced_frame_count": self.coalesced_frame_count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ChangeEvent:
        return cls(
            frame_id=str(data["frame_id"]),
            previous_revision=int(data["previous_revision"]),
            screen_revision=int(data["screen_revision"]),
            monotonic_ns=int(data["monotonic_ns"]),
            diff_score=float(data["diff_score"]),
            changed_regions=tuple(
                Region.from_dict(r) for r in data.get("changed_regions", ())
            ),
            active_window_changed=bool(data.get("active_window_changed", False)),
            coalesced_frame_count=int(data.get("coalesced_frame_count", 1)),
        )
