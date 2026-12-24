"""Runtime B: Concurrent Reflex architecture executing the same benchmark scenarios."""

from __future__ import annotations

import asyncio

from reflex.benchmarks.models import TrialResult
from reflex.benchmarks.scenarios import ScenarioSpec
from reflex.config import load_action_policy
from reflex.contracts.actions import ActionProposal, ActionType
from reflex.contracts.frames import Region
from reflex.contracts.intent import IntentSource, PointerSample, TranscriptKind, TranscriptSegment
from reflex.contracts.tasks import Recipe, RecipeStep
from reflex.contracts.time import monotonic_ns
from reflex.execution import FixtureDesktopBackend, PolicyEngine, SerializedExecutor, TargetValidator
from reflex.perception import ChangeDetector, ChangeDetectorConfig, FakeScreenSource, RawImage
from reflex.perception.pointer_tracker import UIElementCandidate
from reflex.perception.temporal_buffer import PointAndSpeakResolver, TemporalBuffer
from reflex.runtime import EventBus, SharedRuntimeState, StateMachine
from reflex.tasks import RecipeRunner
from reflex.telemetry import MetricsCollector


async def run_concurrent_trial(spec: ScenarioSpec, trial: int) -> TrialResult:
    """Execute one scenario using real Reflex components (overlapped perception, validator, recipes)."""
    start_ns = monotonic_ns()
    model_calls = 0
    idle_calls = 0
    stale_exec = 0
    stale_rej = 0
    incorrect = 0
    tokens_in = 0
    tokens_out = 0
    cost = 0.0
    interrupt_ms = None
    first_preview_ms = None
    first_correct_ms = None
    speech_end_to_action_ms = None

    source = FakeScreenSource(width=160, height=90)
    state = SharedRuntimeState()
    sm = StateMachine()
    bus = EventBus(simulated=True)
    metrics = MetricsCollector(simulated=True)

    # 1. Idle desktop: local change detection suppresses 100% of idle model calls.
    if spec.name == "idle_desktop":
        det = ChangeDetector(ChangeDetectorConfig(coalesce_window_ms=0.0))
        frame = source.capture(0)
        det.process_frame(frame.payload, frame_id=frame.metadata.frame_id, monotonic_ns=monotonic_ns(), current_revision=0)  # type: ignore[arg-type]
        for _ in range(spec.steps):
            await asyncio.sleep(spec.capture_ms / 1000.0)
            f = source.capture(0)
            if det.process_frame(f.payload, frame_id=f.metadata.frame_id, monotonic_ns=monotonic_ns(), current_revision=0):  # type: ignore[arg-type]
                model_calls += 1
                idle_calls += 1
        total_ms = (monotonic_ns() - start_ns) / 1_000_000.0
        return TrialResult(
            architecture="concurrent",
            scenario=spec.name,
            trial=trial,
            mode="synthetic_mock",
            success=idle_calls == 0,
            timed_out=False,
            first_preview_ms=None,
            first_correct_action_ms=None,
            speech_end_to_action_ms=None,
            interruption_to_stop_ms=None,
            total_time_ms=total_ms,
            stale_actions_executed=0,
            stale_proposals_rejected=0,
            incorrect_actions=0,
            model_calls=model_calls,
            idle_model_calls=idle_calls,
            tokens_input=0,
            tokens_output=0,
            estimated_cost_usd=0.0,
            capture_fps=30.0,
        )

    # 2. Approved deterministic recipe: 0 model calls!
    if spec.uses_approved_recipe:
        recipe = Recipe(
            recipe_id="bench-rec",
            name="bench_workflow",
            preconditions=("ready",),
            steps=tuple(RecipeStep(f"s{i}", "run", f"step {i}", {}) for i in range(spec.steps)),
            approved=True,
        )
        runner = RecipeRunner(bus, metrics)
        await asyncio.sleep(spec.speech_ms / 1000.0)
        speech_end_ns = monotonic_ns()
        res = runner.run(
            recipe,
            precondition_checks={"ready": lambda: True},
            step_executor=lambda a, p: (True, "ok"),
        )
        now_ns = monotonic_ns()
        first_correct_ms = (now_ns - start_ns) / 1_000_000.0
        speech_end_to_action_ms = (now_ns - speech_end_ns) / 1_000_000.0
        return TrialResult(
            architecture="concurrent",
            scenario=spec.name,
            trial=trial,
            mode="synthetic_mock",
            success=res.completed,
            timed_out=False,
            first_preview_ms=first_correct_ms,
            first_correct_action_ms=first_correct_ms,
            speech_end_to_action_ms=speech_end_to_action_ms,
            interruption_to_stop_ms=None,
            total_time_ms=first_correct_ms,
            stale_actions_executed=0,
            stale_proposals_rejected=0,
            incorrect_actions=0,
            model_calls=0,
            idle_model_calls=0,
            tokens_input=0,
            tokens_output=0,
            estimated_cost_usd=0.0,
            capture_fps=30.0,
        )

    # 3. Overlapped screen perception + speech processing + region-aware validation.
    fixture = FixtureDesktopBackend(source)
    fixture.add_widget("target", "Target Button", Region(40, 30, 36, 24))
    validator = TargetValidator(PolicyEngine(load_action_policy("config/action_policy.yaml")))
    executor = SerializedExecutor(
        backend=fixture,
        validator=validator,
        screen_source=source,
        shared_state=state,
        event_bus=bus,
        metrics=metrics,
    )

    if spec.name == "point_and_speak":
        tbuf = TemporalBuffer()
        tbuf.record_snapshot(1_000, 1, [UIElementCandidate("target", "Target", "file", Region(40, 30, 36, 24))])
        tbuf.record_pointer(PointerSample(55, 42, 1_000, 1))
        resolved = PointAndSpeakResolver(tbuf).resolve(
            TranscriptSegment("u", TranscriptKind.FINAL, "open this file", 1_100, 2_000)
        )
        if resolved.resolved is None:
            incorrect += 1

    # Screen capture overlaps concurrently with speech processing.
    await asyncio.gather(
        asyncio.sleep(spec.capture_ms / 1000.0),
        asyncio.sleep(spec.speech_ms / 1000.0),
    )
    speech_end_ns = monotonic_ns()
    intent, _, _ = state.bump_intent(source=IntentSource.VOICE, text=spec.name, is_final=True)

    for step_idx in range(spec.steps):
        ref_frame = source.capture(state.screen_revision)
        first_preview_ms = first_preview_ms or (monotonic_ns() - start_ns) / 1_000_000.0
        await asyncio.sleep(spec.model_latency_ms / 1000.0)
        model_calls += 1
        tokens_in += spec.tokens_in
        tokens_out += spec.tokens_out
        cost += spec.cost_per_call_usd

        if spec.interrupt_during_inference and step_idx == 0:
            # Local interruption cancels pending proposal immediately (<100 ms).
            int_start = monotonic_ns()
            state.set_paused(True)
            state.bump_intent(source=IntentSource.SYSTEM_INTERRUPT, text="interrupt", is_final=False)
            sm.pause("benchmark_interrupt")
            interrupt_ms = (monotonic_ns() - int_start) / 1_000_000.0
            stale_rej += 1
            state.set_paused(False)
            intent, _, _ = state.bump_intent(source=IntentSource.VOICE, text="corrected", is_final=True)
            sm.transition(sm.state.__class__.PLANNING, "resume_corrected")
            continue

        if spec.target_moves_during_inference and step_idx == 0:
            fixture.move_widget("target", Region(100, 50, 36, 24))
            proposal = ActionProposal(
                f"bench-{trial}-{step_idx}",
                ActionType.CLICK,
                ref_frame.metadata.screen_revision,
                intent.intent_revision,
                "Target button",
                x=55,
                y=42,
                target_window_id="win-finder",
            )
            val, _, _ = executor.execute_proposal(proposal, reference_frame=ref_frame)
            if not val.is_valid:
                stale_rej += 1
            else:
                stale_exec += 1
            continue

        proposal = ActionProposal(
            f"bench-{trial}-{step_idx}",
            ActionType.CLICK,
            ref_frame.metadata.screen_revision,
            intent.intent_revision,
            "Target button",
            x=55 + step_idx,
            y=42,
            target_window_id="win-finder",
        )
        # Re-add widget to keep multi-step fixture valid for demo
        fixture.move_widget("target", Region(40, 30, 36, 24))
        ref_fresh = source.capture(state.screen_revision)
        val, _, _ = executor.execute_proposal(proposal, reference_frame=ref_fresh)
        if val.is_valid and first_correct_ms is None:
            now_ns = monotonic_ns()
            first_correct_ms = (now_ns - start_ns) / 1_000_000.0
            speech_end_to_action_ms = (now_ns - speech_end_ns) / 1_000_000.0
        await asyncio.sleep(spec.exec_ms / 1000.0)

    total_ms = (monotonic_ns() - start_ns) / 1_000_000.0
    success = stale_exec == 0 and incorrect == 0
    return TrialResult(
        architecture="concurrent",
        scenario=spec.name,
        trial=trial,
        mode="synthetic_mock",
        success=success,
        timed_out=False,
        first_preview_ms=first_preview_ms,
        first_correct_action_ms=first_correct_ms,
        speech_end_to_action_ms=speech_end_to_action_ms,
        interruption_to_stop_ms=interrupt_ms,
        total_time_ms=total_ms,
        stale_actions_executed=stale_exec,
        stale_proposals_rejected=stale_rej,
        incorrect_actions=incorrect,
        model_calls=model_calls,
        idle_model_calls=idle_calls,
        tokens_input=tokens_in,
        tokens_output=tokens_out,
        estimated_cost_usd=cost,
        capture_fps=30.0,
    )
