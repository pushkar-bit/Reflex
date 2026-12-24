"""Core 12-state machine for Project Reflex runtime coordination."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Deque, Dict, FrozenSet, Mapping, Optional, Tuple

from reflex.contracts.time import monotonic_ns


class AgentState(str, Enum):
    """Canonical runtime states defined in PRD §8 and Prompt 1."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    PLANNING = "PLANNING"
    VALIDATING = "VALIDATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RECOVERING = "RECOVERING"
    RECIPE_EXECUTION = "RECIPE_EXECUTION"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    STOPPED = "STOPPED"


ACTIVE_STATES: FrozenSet[AgentState] = frozenset(
    {
        AgentState.LISTENING,
        AgentState.PLANNING,
        AgentState.VALIDATING,
        AgentState.AWAITING_APPROVAL,
        AgentState.EXECUTING,
        AgentState.VERIFYING,
        AgentState.RECOVERING,
        AgentState.RECIPE_EXECUTION,
    }
)

TERMINAL_STATES: FrozenSet[AgentState] = frozenset(
    {
        AgentState.COMPLETED,
        AgentState.STOPPED,
    }
)


def _build_allowed_transitions() -> Dict[AgentState, FrozenSet[AgentState]]:
    base: Dict[AgentState, set[AgentState]] = {
        AgentState.IDLE: {
            AgentState.LISTENING,
            AgentState.PLANNING,
            AgentState.RECIPE_EXECUTION,
        },
        AgentState.LISTENING: {
            AgentState.PLANNING,
            AgentState.IDLE,
        },
        AgentState.PLANNING: {
            AgentState.VALIDATING,
            AgentState.RECOVERING,
            AgentState.COMPLETED,
            AgentState.RECIPE_EXECUTION,
            AgentState.LISTENING,
        },
        AgentState.VALIDATING: {
            AgentState.EXECUTING,
            AgentState.AWAITING_APPROVAL,
            AgentState.RECOVERING,
            AgentState.PLANNING,
            AgentState.LISTENING,
        },
        AgentState.AWAITING_APPROVAL: {
            AgentState.EXECUTING,
            AgentState.RECOVERING,
            AgentState.PLANNING,
            AgentState.IDLE,
            AgentState.LISTENING,
        },
        AgentState.EXECUTING: {
            AgentState.VERIFYING,
            AgentState.RECOVERING,
        },
        AgentState.VERIFYING: {
            AgentState.COMPLETED,
            AgentState.PLANNING,
            AgentState.RECOVERING,
            AgentState.RECIPE_EXECUTION,
        },
        AgentState.RECOVERING: {
            AgentState.PLANNING,
            AgentState.VALIDATING,
            AgentState.AWAITING_APPROVAL,
            AgentState.IDLE,
            AgentState.LISTENING,
        },
        AgentState.RECIPE_EXECUTION: {
            AgentState.VERIFYING,
            AgentState.AWAITING_APPROVAL,
            AgentState.PLANNING,
            AgentState.COMPLETED,
            AgentState.RECOVERING,
        },
        # Resuming from PAUSED never jumps straight to EXECUTING;
        # it must re-observe/revalidate through PLANNING, RECIPE_EXECUTION, LISTENING, or IDLE.
        AgentState.PAUSED: {
            AgentState.IDLE,
            AgentState.LISTENING,
            AgentState.PLANNING,
            AgentState.RECIPE_EXECUTION,
        },
        AgentState.COMPLETED: {
            AgentState.IDLE,
            AgentState.LISTENING,
            AgentState.PLANNING,
            AgentState.RECIPE_EXECUTION,
        },
        # Emergency stop requires an explicit reset back to IDLE.
        AgentState.STOPPED: {
            AgentState.IDLE,
        },
    }

    # Invariant: PAUSED is reachable from IDLE and every active state.
    base[AgentState.IDLE].add(AgentState.PAUSED)
    for active in ACTIVE_STATES:
        base[active].add(AgentState.PAUSED)

    # Invariant: STOPPED (emergency stop) is reachable from every other state.
    for state in AgentState:
        if state != AgentState.STOPPED:
            base[state].add(AgentState.STOPPED)

    return {state: frozenset(targets) for state, targets in base.items()}


ALLOWED_TRANSITIONS: Mapping[AgentState, FrozenSet[AgentState]] = _build_allowed_transitions()


class InvalidTransitionError(ValueError):
    """Raised when attempting an illegal state transition."""


@dataclass(frozen=True)
class StateTransition:
    """Immutable audit record of a single state transition."""

    from_state: AgentState
    to_state: AgentState
    reason: str
    monotonic_ns: int
    intent_revision: Optional[int] = None
    screen_revision: Optional[int] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "reason": self.reason,
            "monotonic_ns": self.monotonic_ns,
            "intent_revision": self.intent_revision,
            "screen_revision": self.screen_revision,
        }


TransitionListener = Callable[[StateTransition], None]


class StateMachine:
    """Thread-safe core state machine enforcing allowed transitions and invariants."""

    def __init__(
        self,
        initial_state: AgentState = AgentState.IDLE,
        history_capacity: int = 256,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        if history_capacity < 1:
            raise ValueError(f"history_capacity must be >= 1, got {history_capacity}")
        self._state = initial_state
        self._clock_ns = clock_ns
        self._lock = threading.RLock()
        self._history: Deque[StateTransition] = deque(maxlen=history_capacity)
        self._listeners: list[TransitionListener] = []
        self._last_transition_ns = self._clock_ns()

    @property
    def state(self) -> AgentState:
        with self._lock:
            return self._state

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._state in ACTIVE_STATES

    @property
    def last_transition_ns(self) -> int:
        with self._lock:
            return self._last_transition_ns

    def history(self) -> Tuple[StateTransition, ...]:
        with self._lock:
            return tuple(self._history)

    def add_listener(self, listener: TransitionListener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def remove_listener(self, listener: TransitionListener) -> None:
        with self._lock:
            self._listeners = [cb for cb in self._listeners if cb != listener]

    def can_transition(self, target: AgentState) -> bool:
        with self._lock:
            return target in ALLOWED_TRANSITIONS[self._state]

    def transition(
        self,
        target: AgentState,
        reason: str,
        *,
        intent_revision: Optional[int] = None,
        screen_revision: Optional[int] = None,
    ) -> StateTransition:
        if not reason.strip():
            raise ValueError("State transition reason must be non-empty")

        with self._lock:
            current = self._state
            allowed = ALLOWED_TRANSITIONS[current]
            if target not in allowed:
                raise InvalidTransitionError(
                    f"Illegal transition {current.value} -> {target.value} (reason: {reason})"
                )
            now_ns = self._clock_ns()
            if now_ns < self._last_transition_ns:
                raise ValueError(
                    f"Monotonic clock regression: {now_ns} < {self._last_transition_ns}"
                )
            record = StateTransition(
                from_state=current,
                to_state=target,
                reason=reason,
                monotonic_ns=now_ns,
                intent_revision=intent_revision,
                screen_revision=screen_revision,
            )
            self._state = target
            self._last_transition_ns = now_ns
            self._history.append(record)
            listeners = tuple(self._listeners)

        for listener in listeners:
            listener(record)
        return record

    def pause(
        self,
        reason: str = "user_pause",
        *,
        intent_revision: Optional[int] = None,
        screen_revision: Optional[int] = None,
    ) -> Optional[StateTransition]:
        """Transition to PAUSED from any active state or IDLE; no-op if already PAUSED."""
        with self._lock:
            if self._state == AgentState.PAUSED:
                return None
            return self.transition(
                AgentState.PAUSED,
                reason,
                intent_revision=intent_revision,
                screen_revision=screen_revision,
            )

    def stop(
        self,
        reason: str = "emergency_stop",
        *,
        intent_revision: Optional[int] = None,
        screen_revision: Optional[int] = None,
    ) -> Optional[StateTransition]:
        """Emergency stop reachable from every state; no-op if already STOPPED."""
        with self._lock:
            if self._state == AgentState.STOPPED:
                return None
            return self.transition(
                AgentState.STOPPED,
                reason,
                intent_revision=intent_revision,
                screen_revision=screen_revision,
            )

    def reset(self, reason: str = "explicit_reset") -> Optional[StateTransition]:
        """Reset back to IDLE; no-op if already IDLE."""
        with self._lock:
            if self._state == AgentState.IDLE:
                return None
            return self.transition(AgentState.IDLE, reason)
