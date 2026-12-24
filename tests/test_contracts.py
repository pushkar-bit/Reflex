"""Unit tests for typed shared contracts and monotonic clock helpers."""

from __future__ import annotations

import json
import unittest

from reflex.contracts import (
    ActionProposal,
    ActionType,
    AdvisoryRisk,
    ChangeEvent,
    DisplayGeometry,
    EventCategory,
    EventSeverity,
    ExecutionResult,
    ExecutionStatus,
    FrameMetadata,
    FramePacket,
    IntentRevision,
    IntentSource,
    LatencyBreakdown,
    MetricSample,
    PointerSample,
    Recipe,
    RecipeStep,
    Region,
    StepStatus,
    TaskCheckpoint,
    TaskStatus,
    TaskStep,
    TelemetryEvent,
    TranscriptKind,
    TranscriptSegment,
    ValidationResult,
    ValidationStatus,
    elapsed_ms,
    monotonic_ms,
    monotonic_ns,
    utc_iso_now,
)


class TestTimeHelpers(unittest.TestCase):
    def test_monotonic_and_elapsed(self) -> None:
        start = monotonic_ns()
        end = start + 25_000_000
        self.assertGreaterEqual(monotonic_ms(), 0.0)
        self.assertAlmostEqual(elapsed_ms(start, end), 25.0, places=5)
        self.assertIn("T", utc_iso_now())

    def test_elapsed_rejects_regression(self) -> None:
        with self.assertRaises(ValueError):
            elapsed_ms(100, 99)


class TestFrameContracts(unittest.TestCase):
    def test_region_and_display_geometry(self) -> None:
        region = Region(x=10, y=20, width=100, height=50)
        self.assertTrue(region.contains(10, 20))
        self.assertFalse(region.contains(110, 20))
        self.assertEqual(Region.from_dict(region.to_dict()), region)

        geom = DisplayGeometry(
            display_id="main",
            origin_x=0,
            origin_y=0,
            width=1440,
            height=900,
            scale_factor=2.0,
        )
        self.assertTrue(geom.contains(1439, 899))
        self.assertFalse(geom.contains(1440, 0))
        self.assertEqual(DisplayGeometry.from_dict(geom.to_dict()), geom)

        with self.assertRaises(ValueError):
            Region(x=0, y=0, width=0, height=10)
        with self.assertRaises(ValueError):
            DisplayGeometry(display_id="main", origin_x=0, origin_y=0, width=100, height=100, scale_factor=0)

    def test_frame_metadata_packet_and_change_event(self) -> None:
        geom = DisplayGeometry(display_id="d0", origin_x=0, origin_y=0, width=1920, height=1080)
        meta = FrameMetadata(
            frame_id="f-1",
            screen_revision=3,
            monotonic_ns=monotonic_ns(),
            geometry=geom,
            content_hash="abc123",
            overlay_excluded=True,
        )
        self.assertEqual(FrameMetadata.from_dict(json.loads(json.dumps(meta.to_dict()))), meta)
        packet = FramePacket(metadata=meta, payload=b"bytes")
        self.assertNotIn("bytes", repr(packet))

        evt = ChangeEvent(
            frame_id="f-2",
            previous_revision=3,
            screen_revision=4,
            monotonic_ns=meta.monotonic_ns + 1000,
            diff_score=0.12,
            changed_regions=(Region(x=5, y=5, width=40, height=40),),
            coalesced_frame_count=3,
        )
        self.assertEqual(ChangeEvent.from_dict(evt.to_dict()), evt)

        with self.assertRaises(ValueError):
            ChangeEvent(
                frame_id="bad",
                previous_revision=5,
                screen_revision=4,
                monotonic_ns=10,
                diff_score=0.1,
            )


class TestIntentContracts(unittest.TestCase):
    def test_partial_transcript_cannot_authorize_execution(self) -> None:
        partial = TranscriptSegment(
            utterance_id="u1",
            kind=TranscriptKind.PARTIAL,
            text="open youtube",
            start_monotonic_ns=10,
            end_monotonic_ns=50,
            confidence=0.7,
        )
        self.assertFalse(partial.authorizes_execution)
        self.assertEqual(TranscriptSegment.from_dict(partial.to_dict()), partial)

        final = TranscriptSegment(
            utterance_id="u1",
            kind=TranscriptKind.FINAL,
            text="open spotify",
            start_monotonic_ns=10,
            end_monotonic_ns=90,
            confidence=0.95,
        )
        self.assertTrue(final.authorizes_execution)
        self.assertTrue(final.is_final_for_utterance)

    def test_intent_revision_and_pointer_sample(self) -> None:
        partial_intent = IntentRevision(
            intent_revision=1,
            source=IntentSource.VOICE,
            text="open you",
            is_final=False,
            created_monotonic_ns=100,
        )
        self.assertFalse(partial_intent.authorizes_execution)

        final_intent = IntentRevision(
            intent_revision=2,
            source=IntentSource.TYPED,
            text="open spotify",
            is_final=True,
            created_monotonic_ns=200,
            supersedes_revision=1,
        )
        self.assertTrue(final_intent.authorizes_execution)
        self.assertEqual(IntentRevision.from_dict(final_intent.to_dict()), final_intent)

        interrupt = IntentRevision(
            intent_revision=3,
            source=IntentSource.SYSTEM_INTERRUPT,
            text="stop",
            is_final=True,
            created_monotonic_ns=250,
            supersedes_revision=2,
        )
        self.assertFalse(interrupt.authorizes_execution)

        pointer = PointerSample(
            x=420,
            y=280,
            monotonic_ns=150,
            screen_revision=2,
            accessibility_label="report.pdf",
        )
        self.assertEqual(PointerSample.from_dict(pointer.to_dict()), pointer)


class TestActionContracts(unittest.TestCase):
    def test_all_valid_action_proposals_round_trip(self) -> None:
        proposals = [
            ActionProposal(
                request_id="r1",
                action=ActionType.CLICK,
                screen_revision=1,
                intent_revision=1,
                target_description="Open folder",
                advisory_risk=AdvisoryRisk.LOW,
                x=420,
                y=280,
            ),
            ActionProposal(
                request_id="r2",
                action=ActionType.DOUBLE_CLICK,
                screen_revision=1,
                intent_revision=1,
                target_description="Open project",
                element_ref="ax:row:2",
            ),
            ActionProposal(
                request_id="r3",
                action=ActionType.TYPE,
                screen_revision=1,
                intent_revision=1,
                target_description="Search input",
                text="spotify",
            ),
            ActionProposal(
                request_id="r4",
                action=ActionType.SCROLL,
                screen_revision=1,
                intent_revision=1,
                target_description="File list",
                scroll_dy=-300,
            ),
            ActionProposal(
                request_id="r5",
                action=ActionType.KEYPRESS,
                screen_revision=1,
                intent_revision=1,
                target_description="Submit search",
                key="enter",
            ),
            ActionProposal(
                request_id="r6",
                action=ActionType.HOTKEY,
                screen_revision=1,
                intent_revision=1,
                target_description="Spotlight",
                keys=("command", "space"),
            ),
            ActionProposal(
                request_id="r7",
                action=ActionType.WAIT,
                screen_revision=1,
                intent_revision=1,
                target_description="Wait for app load",
                wait_ms=250,
            ),
            ActionProposal(
                request_id="r8",
                action=ActionType.STOP,
                screen_revision=1,
                intent_revision=1,
                target_description="Emergency stop",
            ),
        ]
        for proposal in proposals:
            reloaded = ActionProposal.from_dict(json.loads(json.dumps(proposal.to_dict())))
            self.assertEqual(reloaded, proposal)

    def test_invalid_action_proposals_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ActionProposal(
                request_id="bad1",
                action=ActionType.CLICK,
                screen_revision=1,
                intent_revision=1,
                target_description="Missing coords",
            )
        with self.assertRaises(ValueError):
            ActionProposal(
                request_id="bad2",
                action=ActionType.CLICK,
                screen_revision=1,
                intent_revision=1,
                target_description="Partial coords",
                x=10,
            )
        with self.assertRaises(ValueError):
            ActionProposal(
                request_id="bad3",
                action=ActionType.TYPE,
                screen_revision=1,
                intent_revision=1,
                target_description="Empty text",
                text="",
            )
        with self.assertRaises(ValueError):
            ActionProposal(
                request_id="bad4",
                action=ActionType.SCROLL,
                screen_revision=1,
                intent_revision=1,
                target_description="Zero scroll",
            )
        with self.assertRaises(ValueError):
            ActionProposal(
                request_id="bad5",
                action=ActionType.HOTKEY,
                screen_revision=1,
                intent_revision=1,
                target_description="Empty keys",
            )

    def test_validation_and_execution_results(self) -> None:
        val = ValidationResult(
            request_id="r1",
            status=ValidationStatus.VALID,
            reason="Fresh target within scope",
            validated_monotonic_ns=1000,
            policy_rule_id="allow_pointer_interaction_in_scope",
            region_score=0.99,
        )
        self.assertTrue(val.is_valid)
        self.assertEqual(ValidationResult.from_dict(val.to_dict()), val)

        res = ExecutionResult(
            request_id="r1",
            status=ExecutionStatus.DRY_RUN,
            action=ActionType.CLICK,
            started_monotonic_ns=1_000_000,
            finished_monotonic_ns=6_000_000,
            message="Logged only",
            reversible=False,
        )
        self.assertAlmostEqual(res.duration_ms, 5.0)
        self.assertEqual(ExecutionResult.from_dict(res.to_dict()), res)


class TestTaskAndTelemetryContracts(unittest.TestCase):
    def test_completed_step_requires_evidence(self) -> None:
        with self.assertRaises(ValueError):
            TaskStep(step_id="s1", description="Rename file 1", status=StepStatus.COMPLETED)

    def test_task_checkpoint_and_recipe_round_trip(self) -> None:
        checkpoint = TaskCheckpoint(
            task_id="t1",
            goal="Rename five files",
            intent_revision=2,
            status=TaskStatus.PAUSED,
            steps=(
                TaskStep("s1", "Rename file 1", StepStatus.COMPLETED, evidence="file_1_new.txt observed"),
                TaskStep("s2", "Rename file 2", StepStatus.PENDING),
            ),
            updated_monotonic_ns=500,
        )
        self.assertEqual(len(checkpoint.completed_steps), 1)
        self.assertEqual(checkpoint.next_step.step_id, "s2")  # type: ignore[union-attr]
        self.assertEqual(TaskCheckpoint.from_dict(checkpoint.to_dict()), checkpoint)

        recipe = Recipe(
            recipe_id="rec-1",
            name="start_project",
            preconditions=("project_folder_exists",),
            steps=(
                RecipeStep(
                    step_id="rs1",
                    action="open_project",
                    description="Open project folder",
                    parameters={"path": "~/projects/demo"},
                ),
            ),
            allowed_apps=("Finder", "Terminal"),
            verification_checks=("server_responding",),
            approved=False,
        )
        self.assertEqual(Recipe.from_dict(recipe.to_dict()), recipe)

    def test_telemetry_and_metrics_contracts(self) -> None:
        evt = TelemetryEvent(
            event_id="e1",
            event_type="frame_captured",
            category=EventCategory.PERCEPTION,
            severity=EventSeverity.DEBUG,
            monotonic_ns=1234,
            screen_revision=1,
            payload={"fps": 30.0},
            simulated=True,
        )
        self.assertEqual(TelemetryEvent.from_dict(evt.to_dict()), evt)

        sample = MetricSample(
            name="capture_fps",
            value=29.8,
            unit="fps",
            monotonic_ns=1234,
            simulated=True,
            tags={"backend": "fake"},
        )
        self.assertEqual(MetricSample.from_dict(sample.to_dict()), sample)

        latency = LatencyBreakdown(
            speech_onset_to_pause_ms=12.4,
            inference_ms=480.0,
            tokens_input=350,
            tokens_output=42,
            estimated_cost_usd=0.002,
            simulated=True,
        )
        self.assertEqual(latency.to_dict()["speech_onset_to_pause_ms"], 12.4)
        with self.assertRaises(ValueError):
            LatencyBreakdown(inference_ms=-1.0)


if __name__ == "__main__":
    unittest.main()
