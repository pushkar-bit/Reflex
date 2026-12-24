"""Phase 6 tests: ghost cursor, overlay exclusion, controls, point-and-speak, multi-monitor."""

from __future__ import annotations

import unittest

from reflex.contracts import (
    DisplayGeometry,
    PointerSample,
    Region,
    TranscriptKind,
    TranscriptSegment,
)
from reflex.overlay import GhostCursorController, GhostCursorState, OverlayControls
from reflex.perception.pointer_tracker import CoordinateMapper, UIElementCandidate
from reflex.perception.temporal_buffer import PointAndSpeakResolver, TemporalBuffer
from reflex.runtime import EventBus


class TestGhostCursor(unittest.TestCase):
    def test_states_labels_cancel_and_overlay_exclusion_fallback(self) -> None:
        bus = EventBus()
        seen = []
        bus.add_handler(seen.append)
        gc = GhostCursorController(event_bus=bus, exclude_from_capture=False, preview_delay_ms=120)
        snap = gc.show(
            x=210,
            y=95,
            label="  Open   backend folder  ",
            state=GhostCursorState.PROPOSED,
            target_region=Region(180, 60, 70, 70),
            request_id="req-1",
        )
        self.assertEqual(snap.label, "Open backend folder")
        self.assertEqual(snap.state, GhostCursorState.PROPOSED)
        # When OS capture exclusion is disabled, change detector gets the overlay exclusion box.
        self.assertEqual(len(gc.exclusion_regions()), 1)

        stopped = []
        controls = OverlayControls(gc, on_stop=stopped.append)
        controls.cancel_preview()
        self.assertTrue(gc.is_preview_cancelled("req-1"))
        self.assertEqual(gc.snapshot.state, GhostCursorState.HIDDEN)
        self.assertEqual(gc.exclusion_regions(), ())
        controls.stop("user_clicked_stop")
        self.assertEqual(stopped, ["user_clicked_stop"])


class TestPointAndSpeak(unittest.TestCase):
    def _build_fixture(self) -> tuple[TemporalBuffer, PointAndSpeakResolver, list[UIElementCandidate]]:
        buf = TemporalBuffer()
        items = [
            UIElementCandidate("f1", "frontend", "folder", Region(100, 60, 60, 60)),
            UIElementCandidate("f2", "backend", "folder", Region(200, 60, 60, 60)),
            UIElementCandidate("doc", "notes.md", "file", Region(300, 60, 60, 60)),
        ]
        buf.record_snapshot(monotonic_ns=1_000, screen_revision=1, candidates=items)
        buf.record_pointer(PointerSample(x=220, y=85, monotonic_ns=1_000, screen_revision=1))
        return buf, PointAndSpeakResolver(buf), items

    def test_pointer_movement_after_speech_still_resolves_utterance_target(self) -> None:
        buf, resolver, items = self._build_fixture()
        # User moves pointer away AFTER speaking
        buf.record_pointer(PointerSample(x=50, y=50, monotonic_ns=5_000, screen_revision=1))
        seg = TranscriptSegment("u1", TranscriptKind.FINAL, "open this folder", 1_100, 2_000)
        resolved = resolver.resolve(seg)
        self.assertFalse(resolved.needs_clarification)
        self.assertEqual(resolved.resolved.element_id, "f2")  # type: ignore[union-attr]
        self.assertTrue(resolver.revalidate_target(resolved.resolved, items))  # type: ignore[arg-type]

        # If target moved before execution, revalidation catches it
        moved = [
            UIElementCandidate("f2", "backend", "folder", Region(260, 60, 60, 60)),
        ]
        self.assertFalse(resolver.revalidate_target(resolved.resolved, moved))  # type: ignore[arg-type]

    def test_ordinal_and_ambiguous_references(self) -> None:
        buf, resolver, _ = self._build_fixture()
        seg_ord = TranscriptSegment("u2", TranscriptKind.FINAL, "open the second one", 1_200, 2_000)
        res_ord = resolver.resolve(seg_ord)
        self.assertFalse(res_ord.needs_clarification)
        self.assertEqual(res_ord.resolved.element_id, "f2")  # type: ignore[union-attr]

        # Add overlapping items to force ambiguity
        buf.record_snapshot(
            monotonic_ns=2_500,
            screen_revision=2,
            candidates=[
                UIElementCandidate("a", "item_a", "file", Region(100, 100, 60, 60)),
                UIElementCandidate("b", "item_b", "file", Region(110, 105, 60, 60)),
            ],
        )
        buf.record_pointer(PointerSample(x=130, y=130, monotonic_ns=2_500, screen_revision=2))
        seg_amb = TranscriptSegment("u3", TranscriptKind.FINAL, "delete this file", 2_600, 3_000)
        res_amb = resolver.resolve(seg_amb)
        self.assertTrue(res_amb.needs_clarification)
        self.assertIsNone(res_amb.resolved)
        self.assertEqual(len(res_amb.candidates), 2)

    def test_multi_monitor_and_retina_scaling(self) -> None:
        primary = DisplayGeometry("main", 0, 0, 1440, 900, scale_factor=2.0)
        external = DisplayGeometry("ext", 1440, 0, 1920, 1080, scale_factor=1.0)
        self.assertEqual(CoordinateMapper.find_display_for_point(1600, 200, [primary, external]), external)
        px, py = CoordinateMapper.logical_to_physical(100, 50, primary)
        self.assertEqual((px, py), (200, 100))
        self.assertEqual(CoordinateMapper.physical_to_logical(px, py, primary), (100, 50))
        shifted = CoordinateMapper.apply_window_offset(Region(10, 20, 30, 40), 15, -5)
        self.assertEqual(shifted, Region(25, 15, 30, 40))


if __name__ == "__main__":
    unittest.main()
