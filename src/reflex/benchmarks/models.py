"""Benchmark trial result contract shared by sequential baseline and concurrent runtimes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class TrialResult:
    architecture: str  # sequential | concurrent
    scenario: str
    trial: int
    mode: str  # synthetic_mock | live_model
    success: bool
    timed_out: bool
    first_preview_ms: Optional[float]
    first_correct_action_ms: Optional[float]
    speech_end_to_action_ms: Optional[float]
    interruption_to_stop_ms: Optional[float]
    total_time_ms: float
    stale_actions_executed: int
    stale_proposals_rejected: int
    incorrect_actions: int
    model_calls: int
    idle_model_calls: int
    tokens_input: int
    tokens_output: int
    estimated_cost_usd: float
    capture_fps: float
    memory_rss_mb: Optional[float] = None
    error: Optional[str] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "architecture": self.architecture,
            "scenario": self.scenario,
            "trial": self.trial,
            "mode": self.mode,
            "success": self.success,
            "timed_out": self.timed_out,
            "first_preview_ms": self.first_preview_ms,
            "first_correct_action_ms": self.first_correct_action_ms,
            "speech_end_to_action_ms": self.speech_end_to_action_ms,
            "interruption_to_stop_ms": self.interruption_to_stop_ms,
            "total_time_ms": self.total_time_ms,
            "stale_actions_executed": self.stale_actions_executed,
            "stale_proposals_rejected": self.stale_proposals_rejected,
            "incorrect_actions": self.incorrect_actions,
            "model_calls": self.model_calls,
            "idle_model_calls": self.idle_model_calls,
            "tokens_input": self.tokens_input,
            "tokens_output": self.tokens_output,
            "estimated_cost_usd": self.estimated_cost_usd,
            "capture_fps": self.capture_fps,
            "memory_rss_mb": self.memory_rss_mb,
            "error": self.error,
        }
