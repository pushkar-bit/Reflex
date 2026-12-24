"""Phase 2 tests: concurrent runtime, latest-frame backpressure, change detection, CLI."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from reflex.contracts import (
    ActionProposal,
    ActionType,
    EventCategory,
    IntentSource,
    Region,
)
from reflex.perception import (
    CapturePermissionError,
    ChangeDetector,
    ChangeDetectorConfig,
    FakeScreenSource,
    RawImage,
    dhash64,
    hamming_similarity,
)
from reflex.runtime import (
    AgentState,
    BoundedActionChannel,
    CancellationTokenSource,
    ConcurrentRuntime,
    EventBus,
    EventPriority,
    LatestFrameSlot,
    PriorityScheduler,
    SharedRuntimeState,
    StateMachine,
)
from reflex.telemetry import JsonlEventLogger, percentile


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestLatestFrameAndBackpressure(unittest.TestCase):
    def test_latest_frame_slot_overwrites_and_bounds_to_one(self) -> None:
        source = FakeScreenSource(width=64, height=36)
        slot = LatestFrameSlot()
        self.assertEqual(slot.capacity, 1)

        f1 = source.capture(1)
        f2 = source.capture(2)
        f3 = source.capture(3)
        self.assertFalse(slot.put(f1))
        self.assertTrue(slot.put(f2))
        self.assertTrue(slot.put(f3))
        self.assertEqual(slot.dropped_count, 2)
        self.assertEqual(slot.take_if_new().metadata.frame_id, f3.metadata.frame_id)  # type: ignore[union-attr]
        self.assertIsNone(slot.take_if_new())

    def test_priority_scheduler_orders_stop_above_screen_change_and_coalesces(self) -> None:
        sched = PriorityScheduler(capacity=8)
        sched.submit(EventPriority.SCREEN_CHANGE, "change1", screen_revision=1)
        sched.submit(EventPriority.SCREEN_CHANGE, "change2", screen_revision=2)
        sched.submit(EventPriority.USER_INTENT, "intent", intent_revision=1)
        sched.submit(EventPriority.INTERRUPT, "interrupt", intent_revision=2)
        sched.submit(EventPriority.STOP, "stop", intent_revision=2)

        self.assertEqual(sched.coalesced_count, 1)
        self.assertEqual(sched.pop_nowait().kind, "stop")  # type: ignore[union-attr]
        self.assertEqual(sched.pop_nowait().kind, "interrupt")  # type: ignore[union-attr]
        self.assertEqual(sched.pop_nowait().kind, "intent")  # type: ignore[union-attr]
        self.assertEqual(sched.pop_nowait().kind, "change2")  # type: ignore[union-attr]
        self.assertIsNone(sched.pop_nowait())

    def test_bounded_action_channel_purges_stale_revisions(self) -> None:
        channel = BoundedActionChannel(capacity=2)
        p1 = ActionProposal("r1", ActionType.WAIT, 1, 1, "wait1")
        p2 = ActionProposal("r2", ActionType.WAIT, 2, 2, "wait2")
        p3 = ActionProposal("r3", ActionType.WAIT, 3, 3, "wait3")
        self.assertTrue(channel.put(p1))
        self.assertTrue(channel.put(p2))
        self.assertFalse(channel.put(p3))
        self.assertEqual(channel.dropped_count, 1)
        purged = channel.purge_stale(min_intent_revision=2)
        self.assertEqual([p.request_id for p in purged], ["r1"])
        self.assertEqual(channel.get_nowait().request_id, "r2")  # type: ignore[union-attr]


class TestChangeDetection(unittest.TestCase):
    def test_static_screen_emits_no_repeat_change_and_ignore_region_works(self) -> None:
        detector = ChangeDetector(
            ChangeDetectorConfig(
                global_threshold=0.02,
                region_threshold=0.05,
                coalesce_window_ms=0.0,
                ignore_regions=(Region(x=0, y=0, width=40, height=30),),
            )
        )
        base = RawImage.solid(160, 120, (10, 10, 10))
        first = detector.process_frame(
            base, frame_id="f1", monotonic_ns=1_000, current_revision=0, active_window_id="w1"
        )
        self.assertIsNotNone(first)
        # Identical frame -> None
        self.assertIsNone(
            detector.process_frame(
                base, frame_id="f2", monotonic_ns=2_000, current_revision=1, active_window_id="w1"
            )
        )
        # Change strictly inside ignored region (e.g., clock area) -> None
        with_clock = base.with_rect(Region(x=2, y=2, width=16, height=12), (240, 240, 240))
        self.assertIsNone(
            detector.process_frame(
                with_clock, frame_id="f3", monotonic_ns=3_000, current_revision=1, active_window_id="w1"
            )
        )
        # Meaningful change outside ignored region -> ChangeEvent
        with_button = base.with_rect(Region(x=80, y=60, width=50, height=30), (200, 100, 255))
        evt = detector.process_frame(
            with_button, frame_id="f4", monotonic_ns=4_000, current_revision=1, active_window_id="w1"
        )
        self.assertIsNotNone(evt)
        self.assertGreater(len(evt.changed_regions), 0)  # type: ignore[union-attr]

    def test_coalescing_window_batches_rapid_changes(self) -> None:
        detector = ChangeDetector(ChangeDetectorConfig(coalesce_window_ms=50.0))
        base = RawImage.solid(160, 120, (0, 0, 0))
        detector.process_frame(base, frame_id="f1", monotonic_ns=0, current_revision=0, active_window_id="w1")
        c1 = base.with_rect(Region(x=40, y=40, width=40, height=40), (255, 0, 0))
        c2 = base.with_rect(Region(x=40, y=40, width=40, height=40), (0, 255, 0))
        self.assertIsNone(
            detector.process_frame(
                c1, frame_id="f2", monotonic_ns=10_000_000, current_revision=1, active_window_id="w1"
            )
        )
        merged = detector.process_frame(
            c2, frame_id="f3", monotonic_ns=70_000_000, current_revision=1, active_window_id="w1"
        )
        self.assertIsNotNone(merged)
        self.assertEqual(merged.coalesced_frame_count, 2)  # type: ignore[union-attr]

    def test_dhash_similarity(self) -> None:
        a = RawImage.solid(64, 64, (20, 20, 20)).with_rect(Region(0, 0, 32, 64), (200, 200, 200))
        b = RawImage.solid(64, 64, (20, 20, 20)).with_rect(Region(32, 0, 32, 64), (200, 200, 200))
        self.assertEqual(hamming_similarity(dhash64(a), dhash64(a)), 1.0)
        self.assertLess(hamming_similarity(dhash64(a), dhash64(b)), 1.0)

    def test_min_changed_tiles_suppresses_tiny_single_tile_jitter(self) -> None:
        detector = ChangeDetector(
            ChangeDetectorConfig(
                global_threshold=0.035,
                region_threshold=0.12,
                perceptual_similarity_cutoff=0.92,
                coalesce_window_ms=0.0,
                min_changed_tiles=2,
            )
        )
        base = RawImage.solid(160, 120, (20, 20, 20))
        detector.process_frame(base, frame_id="f0", monotonic_ns=0, current_revision=0, active_window_id="w1")
        # Small single-tile flicker (e.g. FPS badge / blinking cursor)
        jitter = base.with_rect(Region(x=4, y=4, width=10, height=10), (200, 200, 200))
        self.assertIsNone(
            detector.process_frame(jitter, frame_id="f1", monotonic_ns=1_000, current_revision=1, active_window_id="w1")
        )
        # Real multi-tile window change still fires immediately
        real_change = base.with_rect(Region(x=40, y=40, width=80, height=50), (220, 220, 220))
        evt = detector.process_frame(
            real_change, frame_id="f2", monotonic_ns=2_000, current_revision=1, active_window_id="w1"
        )
        self.assertIsNotNone(evt)

    def test_downscale_max_width_preserves_aspect(self) -> None:
        img = RawImage.solid(1512, 982, (10, 20, 30))
        scaled = img.downscale_max_width(960)
        self.assertEqual(scaled.width, 960)
        self.assertLess(scaled.height, 982)
        self.assertEqual(scaled.channels, 3)
        self.assertIs(scaled.downscale_max_width(1200), scaled)


class TestConcurrentRuntime(unittest.TestCase):
    def test_30fps_capture_with_slow_2fps_model_keeps_latest_frame_and_bounded_memory(self) -> None:
        source = FakeScreenSource(width=128, height=72)
        executed: list[ActionProposal] = []
        observed_frames_during_inference: list[int] = []

        async def scenario() -> dict[str, object]:
            rt = ConcurrentRuntime(
                screen_source=source,
                change_detector=ChangeDetector(ChangeDetectorConfig(coalesce_window_ms=0.0)),
                target_fps=30.0,
                observe_only=False,
                inference_cb=slow_infer,
                execution_cb=exec_cb,
            )
            rt.state.bump_intent(source=IntentSource.TYPED, text="click target", is_final=True)
            rt.scheduler.submit(EventPriority.USER_INTENT, "intent", intent_revision=1)
            task = asyncio.create_task(rt.run(duration_seconds=0.35))
            for step in range(4):
                await asyncio.sleep(0.05)
                source.set_rect(
                    Region(x=10 + step * 20, y=10, width=20, height=20), (220, 50 + step * 40, 80)
                )
            return await task

        async def slow_infer(
            frame: object, intent: object, cts: CancellationTokenSource
        ) -> ActionProposal:
            start_count = source._counter
            await asyncio.sleep(0.18)  # ~5.5 FPS max (much slower than 30 FPS capture)
            observed_frames_during_inference.append(source._counter - start_count)
            return ActionProposal(
                request_id=cts.request_id,
                action=ActionType.WAIT,
                screen_revision=cts.screen_revision,
                intent_revision=cts.intent_revision,
                target_description="Wait step",
            )

        async def exec_cb(proposal: ActionProposal) -> None:
            executed.append(proposal)

        report = asyncio.run(scenario())
        self.assertGreaterEqual(report["counters"]["frames_captured"], 5)  # type: ignore[index]
        self.assertTrue(any(delta >= 2 for delta in observed_frames_during_inference))
        self.assertGreaterEqual(report["slot_dropped_frames"], 1)  # type: ignore[operator]
        self.assertEqual(report["worker_errors"], [])

    def test_superseded_inference_result_discarded_even_if_provider_ignores_cancel(self) -> None:
        source = FakeScreenSource(width=64, height=36)
        executed: list[ActionProposal] = []

        async def scenario() -> dict[str, object]:
            started = asyncio.Event()

            async def slow_unstoppable_infer(
                frame: object, intent: object, cts: CancellationTokenSource
            ) -> ActionProposal:
                started.set()
                await asyncio.sleep(0.08)
                # Deliberately ignore cts.is_cancelled and return stale proposal
                return ActionProposal(
                    request_id=cts.request_id,
                    action=ActionType.CLICK,
                    screen_revision=cts.screen_revision,
                    intent_revision=cts.intent_revision,
                    target_description="Obsolete YouTube button",
                    x=10,
                    y=10,
                )

            async def exec_cb(proposal: ActionProposal) -> None:
                executed.append(proposal)

            rt = ConcurrentRuntime(
                screen_source=source,
                target_fps=20.0,
                observe_only=False,
                inference_cb=slow_unstoppable_infer,
                execution_cb=exec_cb,
            )
            rt.state.bump_intent(source=IntentSource.VOICE, text="open youtube", is_final=True)
            rt.scheduler.submit(EventPriority.USER_INTENT, "intent", intent_revision=1)
            run_task = asyncio.create_task(rt.run(duration_seconds=0.3))
            await started.wait()
            rt.state.bump_intent(source=IntentSource.VOICE, text="open spotify", is_final=True)
            return await run_task

        report = asyncio.run(scenario())
        self.assertEqual(executed, [])
        self.assertGreaterEqual(report["counters"]["stale_proposals_rejected"], 1)  # type: ignore[index]

    def test_idle_screen_triggers_zero_model_calls(self) -> None:
        source = FakeScreenSource(width=64, height=36)
        model_calls = 0

        async def infer_cb(frame: object, intent: object, cts: CancellationTokenSource) -> None:
            nonlocal model_calls
            model_calls += 1
            return None

        rt = ConcurrentRuntime(
            screen_source=source,
            target_fps=30.0,
            observe_only=False,
            inference_cb=infer_cb,
        )
        report = asyncio.run(rt.run(duration_seconds=0.15))
        self.assertEqual(model_calls, 0)
        self.assertGreaterEqual(report["counters"]["frames_captured"], 2)  # type: ignore[index]

    def test_capture_permission_denial_pauses_gracefully(self) -> None:
        source = FakeScreenSource(width=64, height=36)
        source.inject_error(CapturePermissionError("Screen Recording denied"))
        rt = ConcurrentRuntime(screen_source=source, target_fps=20.0, observe_only=True)
        asyncio.run(rt.run(duration_seconds=0.1))
        self.assertEqual(rt.state_machine.state, AgentState.PAUSED)
        self.assertTrue(rt.state.capture_paused)
        self.assertEqual(len(rt.worker_errors), 1)

    def test_event_bus_emits_state_transitions_and_jsonl_redacts_secrets(self) -> None:
        bus = EventBus()
        sm = StateMachine()
        sm.add_listener(bus.make_state_transition_handler())
        received = []
        bus.add_handler(received.append)

        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = Path(tmpdir) / "events.jsonl"
            with JsonlEventLogger(log_path, flush_each=True) as logger:
                bus.add_handler(logger.log_event)
                sm.transition(AgentState.LISTENING, "speech_onset")
                bus.emit(
                    "debug_secret",
                    EventCategory.SYSTEM,
                    payload={"api_key": "sk-12345", "ok": True},
                )
            lines = log_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)
            first = json.loads(lines[0])
            second = json.loads(lines[1])
            self.assertEqual(first["category"], "state")
            self.assertEqual(first["payload"]["to_state"], "LISTENING")
            self.assertEqual(second["payload"]["api_key"], "[REDACTED]")

    def test_observe_cli_runs_without_actions(self) -> None:
        env = {"PYTHONPATH": str(REPO_ROOT / "src")}
        with tempfile.TemporaryDirectory() as tmpdir:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "reflex.cli",
                    "observe",
                    "--backend",
                    "fake",
                    "--fps",
                    "30",
                    "--duration",
                    "0.25",
                ],
                cwd=REPO_ROOT,
                env={**env, "REFLEX_TELEMETRY_PATH": str(Path(tmpdir) / "obs.jsonl")},
                capture_output=True,
                text=True,
                check=True,
            )
            payload = json.loads(proc.stdout)
            self.assertTrue(payload["observe_only"])
            self.assertGreaterEqual(payload["counters"]["frames_captured"], 3)
            self.assertEqual(payload["counters"]["model_calls"], 0)
            self.assertEqual(payload["counters"]["actions_executed"], 0)
            self.assertAlmostEqual(percentile([10.0, 20.0, 30.0], 50), 20.0)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
