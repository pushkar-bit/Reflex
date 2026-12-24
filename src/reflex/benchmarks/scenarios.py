"""All 10 benchmark scenario definitions from PRD §11.2 and Prompt 9."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    description: str
    capture_ms: float
    speech_ms: float
    model_latency_ms: float
    exec_ms: float
    steps: int = 1
    tokens_in: int = 240
    tokens_out: int = 36
    cost_per_call_usd: float = 0.001
    target_moves_during_inference: bool = False
    interrupt_during_inference: bool = False
    uses_approved_recipe: bool = False


# Scaled synthetic timings keep test runs fast while preserving the exact pipeline overlap ratios.
DEFAULT_SCENARIOS: Tuple[ScenarioSpec, ...] = (
    ScenarioSpec(
        name="open_app",
        description="Open an application or folder (first-action latency)",
        capture_ms=24.0,
        speech_ms=40.0,
        model_latency_ms=80.0,
        exec_ms=4.0,
        steps=1,
    ),
    ScenarioSpec(
        name="moving_target",
        description="Click a target that moves during inference",
        capture_ms=20.0,
        speech_ms=20.0,
        model_latency_ms=60.0,
        exec_ms=4.0,
        steps=2,
        target_moves_during_inference=True,
    ),
    ScenarioSpec(
        name="ui_change_during_inference",
        description="UI changes while model generates coordinates",
        capture_ms=20.0,
        speech_ms=20.0,
        model_latency_ms=60.0,
        exec_ms=4.0,
        steps=2,
        target_moves_during_inference=True,
    ),
    ScenarioSpec(
        name="mid_sentence_correction",
        description="User corrects instruction mid-sentence",
        capture_ms=20.0,
        speech_ms=30.0,
        model_latency_ms=60.0,
        exec_ms=4.0,
        steps=2,
        interrupt_during_inference=True,
    ),
    ScenarioSpec(
        name="manual_takeover",
        description="User manually takes over and resumes",
        capture_ms=20.0,
        speech_ms=20.0,
        model_latency_ms=50.0,
        exec_ms=4.0,
        steps=2,
        interrupt_during_inference=True,
    ),
    ScenarioSpec(
        name="point_and_speak",
        description="Point at a file and say 'open this'",
        capture_ms=24.0,
        speech_ms=35.0,
        model_latency_ms=70.0,
        exec_ms=4.0,
        steps=1,
    ),
    ScenarioSpec(
        name="rename_five_files",
        description="Rename five files with checkpointing",
        capture_ms=15.0,
        speech_ms=20.0,
        model_latency_ms=40.0,
        exec_ms=3.0,
        steps=5,
    ),
    ScenarioSpec(
        name="repeat_recipe",
        description="Repeat an approved workflow using local recipe",
        capture_ms=15.0,
        speech_ms=20.0,
        model_latency_ms=50.0,
        exec_ms=3.0,
        steps=4,
        uses_approved_recipe=True,
    ),
    ScenarioSpec(
        name="idle_desktop",
        description="Idle desktop with no active task",
        capture_ms=15.0,
        speech_ms=0.0,
        model_latency_ms=50.0,
        exec_ms=0.0,
        steps=4,
    ),
    ScenarioSpec(
        name="unexpected_dialog_recovery",
        description="Unexpected dialog appears during workflow",
        capture_ms=20.0,
        speech_ms=20.0,
        model_latency_ms=60.0,
        exec_ms=4.0,
        steps=2,
        target_moves_during_inference=True,
    ),
)
