"""Multi-monitor coordinate mapping, Accessibility candidates, and pointer tracking."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from reflex.contracts.frames import DisplayGeometry, Region
from reflex.contracts.intent import PointerSample


@dataclass(frozen=True)
class UIElementCandidate:
    """Candidate UI item from macOS Accessibility API or visual fallback."""

    element_id: str
    label: str
    role: str
    region: Region
    display_id: str = "primary"
    source: str = "accessibility"  # accessibility | visual_fallback


class CoordinateMapper:
    """Maps pointer coordinates across multi-monitor origins, display scales, and window moves."""

    @staticmethod
    def logical_to_physical(x: float, y: float, geometry: DisplayGeometry) -> Tuple[int, int]:
        px = int(round((x - geometry.origin_x) * geometry.scale_factor))
        py = int(round((y - geometry.origin_y) * geometry.scale_factor))
        return px, py

    @staticmethod
    def physical_to_logical(px: float, py: float, geometry: DisplayGeometry) -> Tuple[int, int]:
        lx = int(round(geometry.origin_x + (px / geometry.scale_factor)))
        ly = int(round(geometry.origin_y + (py / geometry.scale_factor)))
        return lx, ly

    @staticmethod
    def apply_window_offset(region: Region, dx: int, dy: int) -> Region:
        return Region(x=region.x + dx, y=region.y + dy, width=region.width, height=region.height)

    @staticmethod
    def find_display_for_point(
        x: int, y: int, displays: Sequence[DisplayGeometry]
    ) -> Optional[DisplayGeometry]:
        for disp in displays:
            if disp.contains(x, y):
                return disp
        return None


def match_candidates_at_point(
    pointer: PointerSample,
    candidates: Sequence[UIElementCandidate],
    *,
    tolerance_px: int = 12,
) -> list[UIElementCandidate]:
    """Return all UI candidates containing or near pointer coordinates on the same display."""
    matches: list[UIElementCandidate] = []
    for cand in candidates:
        if cand.display_id != pointer.display_id:
            continue
        expanded = Region(
            x=cand.region.x - tolerance_px,
            y=cand.region.y - tolerance_px,
            width=cand.region.width + tolerance_px * 2,
            height=cand.region.height + tolerance_px * 2,
        )
        if expanded.contains(pointer.x, pointer.y):
            matches.append(cand)
    return matches
