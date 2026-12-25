"""Human takeover detector yielding control cleanly without fighting the user's pointer."""

from __future__ import annotations

import threading
from typing import Callable, Optional

from reflex.contracts.intent import IntentSource
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.execution.approval_gate import ApprovalGate
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.runtime.state_machine import AgentState, StateMachine


class HumanTakeoverController:
    """Distinguishes agent-generated input from manual input and yields immediately."""

    def __init__(
        self,
        *,
        shared_state: SharedRuntimeState,
        state_machine: StateMachine,
        event_bus: EventBus,
        approval_gate: Optional[ApprovalGate] = None,
        on_takeover: Optional[Callable[[str], None]] = None,
        agent_input_grace_ms: float = 120.0,
    ) -> None:
        self.state = shared_state
        self.state_machine = state_machine
        self.event_bus = event_bus
        self.approval_gate = approval_gate
        self._on_takeover = on_takeover
        self._agent_grace_ns = int(agent_input_grace_ms * 1_000_000)
        self._lock = threading.Lock()
        self._agent_acting_until_ns = 0
        self._ui_suppress_until_ns = 0
        self._ui_focused = False
        self._takeover_active = False

    @property
    def takeover_active(self) -> bool:
        with self._lock:
            return self._takeover_active

    def set_ui_focused(self, active: bool, *, safety_timeout_ms: float = 15000.0) -> None:
        """Suppress takeover while user is actively typing in the Reflex dashboard UI.

        A safety timeout guarantees suppression auto-expires if a blur event is missed.
        Global hardware hotkeys are matched before `observe_input_event` and stay active.
        """
        with self._lock:
            self._ui_focused = bool(active)
            if active:
                span_ns = int(max(0.0, safety_timeout_ms) * 1_000_000)
                self._ui_suppress_until_ns = max(
                    self._ui_suppress_until_ns, monotonic_ns() + span_ns
                )
            else:
                # Short grace window so clicking Send / blurring input doesn't self-pause.
                self._ui_suppress_until_ns = max(
                    monotonic_ns() + 400_000_000, 0
                )

    def suppress_ui_interaction(self, duration_ms: float = 1500.0) -> None:
        """Briefly suppress takeover around a dashboard-submitted command or button click."""
        span_ns = int(max(0.0, duration_ms) * 1_000_000)
        with self._lock:
            self._ui_suppress_until_ns = max(
                self._ui_suppress_until_ns, monotonic_ns() + span_ns
            )

    def clear_takeover(self) -> None:
        """Clear takeover latch when user explicitly submits a new command or resumes."""
        with self._lock:
            self._takeover_active = False

    def mark_agent_input(self, duration_ms: Optional[float] = None) -> None:
        """Tag upcoming OS input window as agent-generated so self-input isn't mistaken."""
        span_ns = (
            self._agent_grace_ns
            if duration_ms is None
            else int(max(0.0, duration_ms) * 1_000_000)
        )
        with self._lock:
            self._agent_acting_until_ns = max(self._agent_acting_until_ns, monotonic_ns() + span_ns)

    def end_agent_input(self) -> None:
        """Clear the active agent-input window immediately after agent input completes."""
        with self._lock:
            self._agent_acting_until_ns = 0

    def observe_input_event(self, kind: str, *, origin_is_agent: bool = False) -> bool:
        """Return True if manual takeover was triggered."""
        if origin_is_agent:
            return False
        if self.state.stopped or self.state_machine.state == AgentState.STOPPED:
            return False
        if self.state.paused or self.state_machine.state == AgentState.PAUSED:
            return False
        now_ns = monotonic_ns()
        with self._lock:
            if now_ns <= self._agent_acting_until_ns or now_ns <= self._ui_suppress_until_ns:
                return False
            self._takeover_active = True

        self.state.set_paused(True)
        rev, purged, cancelled = self.state.bump_intent(
            source=IntentSource.HUMAN_TAKEOVER,
            text=f"manual_{kind}",
            is_final=False,
            cancel_reason="human_takeover",
        )
        if self.approval_gate is not None:
            self.approval_gate.invalidate_below(rev.intent_revision)
        if self.state_machine.state not in (AgentState.PAUSED, AgentState.STOPPED):
            self.state_machine.pause(
                "human_takeover",
                intent_revision=rev.intent_revision,
                screen_revision=self.state.screen_revision,
            )
        if self._on_takeover is not None:
            self._on_takeover(kind)
        self.event_bus.emit(
            "human_takeover",
            EventCategory.TASK,
            severity=EventSeverity.WARNING,
            intent_revision=rev.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"input_kind": kind, "cancelled": cancelled, "purged": len(purged)},
        )
        return True

    def resume_after_reobserve(
        self,
        reobserve_cb: Callable[[], None],
    ) -> bool:
        """Resume only after fresh desktop observation; never jumps straight to EXECUTING."""
        if self.state.stopped or self.state_machine.state == AgentState.STOPPED:
            return False
        reobserve_cb()
        with self._lock:
            self._takeover_active = False
        self.state.set_paused(False)
        if self.state_machine.can_transition(AgentState.PLANNING):
            self.state_machine.transition(
                AgentState.PLANNING,
                "resume_after_reobserve",
                intent_revision=self.state.intent_revision,
                screen_revision=self.state.screen_revision,
            )
        self.event_bus.emit(
            "task_resumed",
            EventCategory.TASK,
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"reobserved": True},
        )
        return True
