"""Real-time metrics collection and percentile calculations for Project Reflex."""

from __future__ import annotations

import math
import threading
from collections import deque
from typing import Any, Deque, Dict, Mapping, Optional, Sequence


def percentile(values: Sequence[float], pct: float) -> Optional[float]:
    """Compute linear-interpolated percentile (0..100) or None if empty."""
    if not values:
        return None
    if not (0.0 <= pct <= 100.0):
        raise ValueError(f"pct must be in [0, 100], got {pct}")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] + weight * (ordered[high] - ordered[low])


class MetricsCollector:
    """Thread-safe runtime metrics accumulator exposed to CLI, benchmarks, and dashboard."""

    def __init__(self, fps_window_size: int = 60, simulated: bool = False) -> None:
        self._lock = threading.Lock()
        self.simulated = simulated
        self._frame_timestamps_ns: Deque[int] = deque(maxlen=fps_window_size)
        self._counters: Dict[str, int] = {
            "frames_captured": 0,
            "frames_dropped": 0,
            "changes_detected": 0,
            "changes_coalesced": 0,
            "model_calls": 0,
            "idle_model_calls": 0,
            "stale_proposals_rejected": 0,
            "stale_actions_executed": 0,
            "actions_executed": 0,
            "actions_dry_run": 0,
            "actions_failed": 0,
            "interruptions": 0,
            "cancellations": 0,
            "recipe_steps_executed": 0,
            "tokens_input": 0,
            "tokens_output": 0,
        }
        self._estimated_cost_usd = 0.0
        self._latencies: Dict[str, list[float]] = {
            "first_action_ms": [],
            "first_preview_ms": [],
            "speech_onset_to_pause_ms": [],
            "speech_end_to_final_ms": [],
            "inference_ms": [],
            "validation_ms": [],
            "execution_ms": [],
        }

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def record_frame_timestamp(self, timestamp_ns: int) -> None:
        with self._lock:
            self._frame_timestamps_ns.append(timestamp_ns)
            self._counters["frames_captured"] += 1

    def record_latency(self, name: str, value_ms: float) -> None:
        with self._lock:
            self._latencies.setdefault(name, []).append(value_ms)

    def record_usage(self, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
        with self._lock:
            self._counters["tokens_input"] += max(0, tokens_in)
            self._counters["tokens_output"] += max(0, tokens_out)
            self._estimated_cost_usd += max(0.0, cost_usd)

    def capture_fps(self) -> float:
        with self._lock:
            if len(self._frame_timestamps_ns) < 2:
                return 0.0
            span_ns = self._frame_timestamps_ns[-1] - self._frame_timestamps_ns[0]
            if span_ns <= 0:
                return 0.0
            return (len(self._frame_timestamps_ns) - 1) / (span_ns / 1_000_000_000.0)

    def latency_summary(self, name: str) -> Dict[str, Optional[float]]:
        with self._lock:
            samples = list(self._latencies.get(name, ()))
        return {
            "count": float(len(samples)),
            "p50": percentile(samples, 50),
            "p95": percentile(samples, 95),
            "p99": percentile(samples, 99),
        }

    def snapshot(self, extra: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        fps = self.capture_fps()
        with self._lock:
            counters = dict(self._counters)
            cost = self._estimated_cost_usd
            latencies = {
                key: {
                    "count": len(vals),
                    "p50": percentile(vals, 50),
                    "p95": percentile(vals, 95),
                    "p99": percentile(vals, 99),
                }
                for key, vals in self._latencies.items()
            }
        data: Dict[str, Any] = {
            "simulated": self.simulated,
            "capture_fps": round(fps, 2),
            "counters": counters,
            "estimated_cost_usd": round(cost, 6),
            "latencies": latencies,
        }
        if extra:
            data.update(extra)
        return data
