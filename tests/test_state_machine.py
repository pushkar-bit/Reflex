"""Unit tests for the Project Reflex 12-state core state machine."""

from __future__ import annotations

import unittest

from reflex.runtime import (
    ACTIVE_STATES,
    AgentState,
    InvalidTransitionError,
    StateMachine,
    StateTransition,
)


class _FakeClock:
    def __init__(self, start: int = 1000, step: int = 100) -> None:
        self.current = start
        self.step = step

    def __call__(self) -> int:
        self.current += self.step
        return self.current


class TestStateMachine(unittest.TestCase):
    def test_all_twelve_states_exist(self) -> None:
        expected = {
            "IDLE",
            "LISTENING",
            "PLANNING",
            "VALIDATING",
            "AWAITING_APPROVAL",
            "EXECUTING",
            "VERIFYING",
            "RECOVERING",
            "RECIPE_EXECUTION",
            "PAUSED",
            "COMPLETED",
            "STOPPED",
        }
        self.assertEqual({s.value for s in AgentState}, expected)

    def test_happy_path_lifecycle_and_listeners(self) -> None:
        clock = _FakeClock()
        events: list[StateTransition] = []
        sm = StateMachine(clock_ns=clock)
        sm.add_listener(events.append)

        sm.transition(AgentState.LISTENING, "speech_onset", intent_revision=1)
        sm.transition(AgentState.PLANNING, "intent_finalized", intent_revision=1, screen_revision=2)
        sm.transition(AgentState.VALIDATING, "proposal_received", intent_revision=1, screen_revision=2)
        sm.transition(AgentState.EXECUTING, "validated_and_allowed", intent_revision=1, screen_revision=2)
        sm.transition(AgentState.VERIFYING, "input_dispatched", intent_revision=1, screen_revision=2)
        sm.transition(AgentState.COMPLETED, "goal_verified", intent_revision=1, screen_revision=3)

        self.assertEqual(sm.state, AgentState.COMPLETED)
        self.assertEqual(len(events), 6)
        self.assertEqual(len(sm.history()), 6)
        timestamps = [t.monotonic_ns for t in events]
        self.assertEqual(timestamps, sorted(timestamps))

        sm.remove_listener(events.append)
        sm.reset("task_done")
        self.assertEqual(len(events), 6)
        self.assertEqual(sm.state, AgentState.IDLE)

    def test_pause_reachable_from_idle_and_all_active_states(self) -> None:
        for state in {AgentState.IDLE} | set(ACTIVE_STATES):
            sm = StateMachine(initial_state=state)
            rec = sm.pause("user_interrupt")
            self.assertIsNotNone(rec)
            self.assertEqual(sm.state, AgentState.PAUSED)
            self.assertIsNone(sm.pause("already_paused"))

    def test_stop_reachable_from_every_state_and_requires_reset(self) -> None:
        for state in AgentState:
            sm = StateMachine(initial_state=state)
            if state == AgentState.STOPPED:
                self.assertIsNone(sm.stop("redundant"))
            else:
                rec = sm.stop("emergency_stop")
                self.assertIsNotNone(rec)
                self.assertEqual(sm.state, AgentState.STOPPED)

            with self.assertRaises(InvalidTransitionError):
                sm.transition(AgentState.EXECUTING, "must_not_bypass_reset")
            with self.assertRaises(InvalidTransitionError):
                sm.transition(AgentState.PLANNING, "must_reset_first")

            sm.reset("explicit_reset")
            self.assertEqual(sm.state, AgentState.IDLE)

    def test_paused_cannot_jump_directly_to_executing(self) -> None:
        sm = StateMachine(initial_state=AgentState.PAUSED)
        with self.assertRaises(InvalidTransitionError):
            sm.transition(AgentState.EXECUTING, "skip_revalidation")
        sm.transition(AgentState.PLANNING, "reobserve_after_resume")
        self.assertEqual(sm.state, AgentState.PLANNING)

    def test_illegal_transitions_rejected(self) -> None:
        sm = StateMachine(initial_state=AgentState.IDLE)
        with self.assertRaises(InvalidTransitionError):
            sm.transition(AgentState.EXECUTING, "no_intent_or_validation")
        with self.assertRaises(InvalidTransitionError):
            sm.transition(AgentState.VERIFYING, "nothing_executed")

    def test_monotonic_regression_rejected(self) -> None:
        ticks = iter([500, 400])
        sm = StateMachine(clock_ns=lambda: next(ticks))
        with self.assertRaises(ValueError):
            sm.transition(AgentState.LISTENING, "speech_onset")

    def test_history_is_bounded(self) -> None:
        sm = StateMachine(history_capacity=3)
        for _ in range(5):
            sm.transition(AgentState.LISTENING, "listen")
            sm.transition(AgentState.IDLE, "silence")
        self.assertEqual(len(sm.history()), 3)


if __name__ == "__main__":
    unittest.main()
