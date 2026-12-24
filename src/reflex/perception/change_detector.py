"""Local screen change detection with downsampling, perceptual hashing, and coalescing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from reflex.contracts.frames import ChangeEvent, Region
from reflex.perception.images import RawImage, dhash64, hamming_similarity, mean_abs_diff


@dataclass
class ChangeDetectorConfig:
    downsample_width: int = 32
    downsample_height: int = 18
    grid_cols: int = 8
    grid_rows: int = 6
    global_threshold: float = 0.02
    region_threshold: float = 0.05
    perceptual_similarity_cutoff: float = 0.96
    coalesce_window_ms: float = 40.0
    min_changed_tiles: int = 1
    ignore_regions: Tuple[Region, ...] = ()


class ChangeDetector:
    """Detects meaningful visual changes locally and coalesces rapid bursts."""

    def __init__(self, config: Optional[ChangeDetectorConfig] = None) -> None:
        self.config = config or ChangeDetectorConfig()
        self._last_small: Optional[RawImage] = None
        self._last_dhash: Optional[int] = None
        self._last_window_id: Optional[str] = None
        self._last_frame_size: Optional[Tuple[int, int]] = None
        self._pending_change: Optional[ChangeEvent] = None
        self._pending_started_ns: Optional[int] = None
        self._pending_regions: list[Region] = []
        self._pending_max_diff: float = 0.0
        self._pending_count: int = 0
        self._pending_window_changed: bool = False
        self._last_emitted_revision: int = 0

    def reset(self) -> None:
        self._last_small = None
        self._last_dhash = None
        self._last_window_id = None
        self._last_frame_size = None
        self._pending_change = None
        self._pending_started_ns = None
        self._pending_regions.clear()
        self._pending_max_diff = 0.0
        self._pending_count = 0
        self._pending_window_changed = False

    def _is_ignored(self, region: Region, ignore_regions: Sequence[Region]) -> bool:
        for ignored in ignore_regions:
            if (
                region.x >= ignored.x
                and region.y >= ignored.y
                and region.x + region.width <= ignored.x + ignored.width
                and region.y + region.height <= ignored.y + ignored.height
            ):
                return True
        return False

    def _detect_changed_regions(
        self,
        prev_small: RawImage,
        curr_small: RawImage,
        full_width: int,
        full_height: int,
        ignore_regions: Sequence[Region],
    ) -> Tuple[Region, ...]:
        cols = max(1, min(self.config.grid_cols, curr_small.width))
        rows = max(1, min(self.config.grid_rows, curr_small.height))
        cell_w = max(1, curr_small.width // cols)
        cell_h = max(1, curr_small.height // rows)
        changed: list[Region] = []

        for gr in range(rows):
            sy0 = gr * cell_h
            sy1 = curr_small.height if gr == rows - 1 else (gr + 1) * cell_h
            for gc in range(cols):
                sx0 = gc * cell_w
                sx1 = curr_small.width if gc == cols - 1 else (gc + 1) * cell_w
                diff_sum = 0
                count = 0
                for y in range(sy0, sy1):
                    row_off = y * curr_small.width
                    for x in range(sx0, sx1):
                        diff_sum += abs(curr_small.data[row_off + x] - prev_small.data[row_off + x])
                        count += 1
                if count == 0:
                    continue
                tile_diff = diff_sum / (255.0 * count)
                if tile_diff >= self.config.region_threshold:
                    rx = (sx0 * full_width) // curr_small.width
                    ry = (sy0 * full_height) // curr_small.height
                    rw = max(1, ((sx1 - sx0) * full_width) // curr_small.width)
                    rh = max(1, ((sy1 - sy0) * full_height) // curr_small.height)
                    reg = Region(x=rx, y=ry, width=rw, height=rh)
                    if not self._is_ignored(reg, ignore_regions):
                        changed.append(reg)
        return tuple(changed)

    def _compute_masked_diff(
        self,
        prev_small: RawImage,
        curr_small: RawImage,
        full_width: int,
        full_height: int,
        ignore_regions: Sequence[Region],
    ) -> float:
        if not ignore_regions:
            return mean_abs_diff(prev_small, curr_small)
        total = 0
        count = 0
        sw, sh = curr_small.width, curr_small.height
        for y in range(sh):
            fy = (y * full_height) // sh
            row_off = y * sw
            for x in range(sw):
                fx = (x * full_width) // sw
                if any(ig.contains(fx, fy) for ig in ignore_regions):
                    continue
                total += abs(curr_small.data[row_off + x] - prev_small.data[row_off + x])
                count += 1
        return 0.0 if count == 0 else total / (255.0 * count)

    def process_frame(
        self,
        image: RawImage,
        *,
        frame_id: str,
        monotonic_ns: int,
        current_revision: int,
        active_window_id: Optional[str] = None,
        extra_ignore_regions: Sequence[Region] = (),
    ) -> Optional[ChangeEvent]:
        """Compare frame against baseline; return a ChangeEvent when meaningful."""
        small = image.downsample_grayscale(
            self.config.downsample_width, self.config.downsample_height
        )
        current_hash = dhash64(image)
        ignore_regions = tuple(self.config.ignore_regions) + tuple(extra_ignore_regions)

        if self._last_small is None or self._last_frame_size != (image.width, image.height):
            self._last_small = small
            self._last_dhash = current_hash
            self._last_window_id = active_window_id
            self._last_frame_size = (image.width, image.height)
            self._last_emitted_revision = current_revision
            return ChangeEvent(
                frame_id=frame_id,
                previous_revision=current_revision,
                screen_revision=current_revision + 1,
                monotonic_ns=monotonic_ns,
                diff_score=1.0,
                changed_regions=(Region(0, 0, image.width, image.height),),
                active_window_changed=False,
                coalesced_frame_count=1,
            )

        window_changed = active_window_id != self._last_window_id
        diff_score = self._compute_masked_diff(
            self._last_small, small, image.width, image.height, ignore_regions
        )
        similarity = hamming_similarity(self._last_dhash or 0, current_hash)
        changed_regions = self._detect_changed_regions(
            self._last_small, small, image.width, image.height, ignore_regions
        )

        # Ignore tiny visual jitter when neither window, global threshold,
        # perceptual similarity, nor enough region tiles crossed.
        region_triggered = len(changed_regions) >= max(1, self.config.min_changed_tiles)
        is_meaningful = (
            window_changed
            or diff_score >= self.config.global_threshold
            or region_triggered
            or similarity < self.config.perceptual_similarity_cutoff
        )

        if not is_meaningful:
            return self.flush_if_ready(monotonic_ns, current_revision, frame_id)

        self._last_small = small
        self._last_dhash = current_hash
        self._last_window_id = active_window_id

        # If coalescing disabled, emit immediately.
        if self.config.coalesce_window_ms <= 0:
            self._last_emitted_revision = current_revision + 1
            return ChangeEvent(
                frame_id=frame_id,
                previous_revision=current_revision,
                screen_revision=current_revision + 1,
                monotonic_ns=monotonic_ns,
                diff_score=min(1.0, max(0.0, diff_score)),
                changed_regions=changed_regions,
                active_window_changed=window_changed,
                coalesced_frame_count=1,
            )

        if self._pending_started_ns is None:
            self._pending_started_ns = monotonic_ns
            self._pending_regions = list(changed_regions)
            self._pending_max_diff = diff_score
            self._pending_count = 1
            self._pending_window_changed = window_changed
            # Window changes bypass coalescing so stale-window checks react immediately.
            if window_changed:
                return self._emit_pending(frame_id, monotonic_ns, current_revision)
            return None

        self._pending_count += 1
        self._pending_max_diff = max(self._pending_max_diff, diff_score)
        self._pending_window_changed = self._pending_window_changed or window_changed
        seen = {(r.x, r.y, r.width, r.height) for r in self._pending_regions}
        for reg in changed_regions:
            key = (reg.x, reg.y, reg.width, reg.height)
            if key not in seen:
                self._pending_regions.append(reg)
                seen.add(key)

        if window_changed:
            return self._emit_pending(frame_id, monotonic_ns, current_revision)
        return self.flush_if_ready(monotonic_ns, current_revision, frame_id)

    def flush_if_ready(
        self, monotonic_ns: int, current_revision: int, frame_id: str
    ) -> Optional[ChangeEvent]:
        if self._pending_started_ns is None:
            return None
        elapsed_ms = (monotonic_ns - self._pending_started_ns) / 1_000_000.0
        if elapsed_ms >= self.config.coalesce_window_ms:
            return self._emit_pending(frame_id, monotonic_ns, current_revision)
        return None

    def force_flush(
        self, monotonic_ns: int, current_revision: int, frame_id: str
    ) -> Optional[ChangeEvent]:
        if self._pending_started_ns is None:
            return None
        return self._emit_pending(frame_id, monotonic_ns, current_revision)

    def _emit_pending(
        self, frame_id: str, monotonic_ns: int, current_revision: int
    ) -> ChangeEvent:
        evt = ChangeEvent(
            frame_id=frame_id,
            previous_revision=current_revision,
            screen_revision=current_revision + 1,
            monotonic_ns=monotonic_ns,
            diff_score=min(1.0, max(0.0, self._pending_max_diff)),
            changed_regions=tuple(self._pending_regions),
            active_window_changed=self._pending_window_changed,
            coalesced_frame_count=max(1, self._pending_count),
        )
        self._pending_started_ns = None
        self._pending_regions.clear()
        self._pending_max_diff = 0.0
        self._pending_count = 0
        self._pending_window_changed = False
        self._last_emitted_revision = evt.screen_revision
        return evt
