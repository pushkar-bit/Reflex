"""Baseline A: Sequential capture -> infer -> execute loop for fair benchmark comparison."""

from __future__ import annotations

import asyncio
from typing import Dict

from reflex.benchmarks.models import TrialResult
from reflex.benchmarks.scenarios import ScenarioSpec
from reflex.contracts.time import monotonic_ns


async def run_sequential_trial(spec: ScenarioSpec, trial: int) -> TrialResult:
    """Execute one scenario strictly sequentially with no perception/inference overlap."""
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

    if spec.name == "idle_desktop":
        # Sequential baseline polls the model on every idle check cycle.
        for _ in range(spec.steps):
            await asyncio.sleep(spec.capture_ms / 1000.0)
            await asyncio.sleep(spec.model_latency_ms / 1000.0)
            model_calls += 1
            idle_calls += 1
            tokens_in += spec.tokens_in
            tokens_out += spec.tokens_out
            cost += spec.cost_per_call_usd
        total_ms = (monotonic_ns() - start_ns) / 1_000_000.0
        return TrialResult(
            architecture="sequential",
            scenario=spec.name,
            trial=trial,
            mode="synthetic_mock",
            success=True,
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
            tokens_input=tokens_in,
            tokens_output=tokens_out,
            estimated_cost_usd=cost,
            capture_fps=round(1000.0 / max(1.0, spec.capture_ms + spec.model_latency_ms), 2),
        )

    # Sequential pays capture + speech + inference + validation/exec serially.
    await asyncio.sleep(spec.capture_ms / 1000.0)
    await asyncio.sleep(spec.speech_ms / 1000.0)
    speech_end_ns = monotonic_ns()

    for step_idx in range(spec.steps):
        await asyncio.sleep(spec.model_latency_ms / 1000.0)
        model_calls += 1
        tokens_in += spec.tokens_in
        tokens_out += spec.tokens_out
        cost += spec.cost_per_call_usd

        if spec.interrupt_during_inference and step_idx == 0:
            # Sequential waits for inference to finish before honoring interruption.
            interrupt_ms = (monotonic_ns() - speech_end_ns) / 1_000_000.0
            stale_exec += 1
            incorrect += 1
            continue

        await asyncio.sleep(spec.exec_ms / 1000.0)
        if spec.target_moves_during_inference and step_idx == 0:
            # No pre-execution target-region freshness check in naive sequential loop.
            stale_exec += 1
            incorrect += 1
        elif first_correct_ms is None:
            now_ns = monotonic_ns()
            first_preview_ms = (now_ns - start_ns) / 1_000_000.0
            first_correct_ms = first_preview_ms
            speech_end_to_action_ms = (now_ns - speech_end_ns) / 1_000_000.0

    total_ms = (monotonic_ns() - start_ns) / 1_000_000.0
    success = stale_exec == 0 and incorrect == 0
    return TrialResult(
        architecture="sequential",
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
        capture_fps=round(1000.0 / max(1.0, spec.capture_ms + spec.model_latency_ms), 2),
    )


def summarize_by_scenario(results: list[TrialResult]) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    by_name: dict[str, list[TrialResult]] = {}
    for r in results:
        by_name.setdefault(r.scenario, []).append(r)
    for name, items in by_name.items():
        out[name] = {
            "trials": float(len(items)),
            "success_rate": sum(1 for r in items if r.success) / len(items),
            "avg_total_ms": sum(r.total_time_ms for r in items) / len(items),
            "avg_model_calls": sum(r.model_calls for r in items) / len(items),
            "stale_executed": float(sum(r.stale_actions_executed for r in items)),
            "stale_rejected": float(sum(r.stale_proposals_rejected for r in items)),
        }
    return out
