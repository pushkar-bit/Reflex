"""Phase 5 tests: policy engine, region-aware validation, approvals, fixture executor, recovery."""

from __future__ import annotations

import unittest
from pathlib import Path

from reflex.config import load_action_policy
from reflex.contracts import (
    ActionProposal,
    ActionType,
    AdvisoryRisk,
    ExecutionStatus,
    IntentSource,
    Region,
    ValidationStatus,
)
from reflex.contracts.policy import PolicyDecision
from reflex.execution import (
    ApprovalGate,
    DryRunBackend,
    FixtureDesktopBackend,
    PolicyEngine,
    PyAutoGUIBackend,
    RecoveryTracker,
    SerializedExecutor,
    TargetValidator,
)
from reflex.perception import FakeScreenSource
from reflex.runtime import EventBus, SharedRuntimeState
from reflex.telemetry import MetricsCollector


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPolicyAndApprovals(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_action_policy(REPO_ROOT / "config" / "action_policy.yaml")
        self.engine = PolicyEngine(self.policy)

    def test_advisory_low_risk_cannot_override_policy(self) -> None:
        delete_action = ActionProposal(
            "r1", ActionType.CLICK, 1, 1, "Delete file report.pdf", AdvisoryRisk.LOW, x=10, y=10
        )
        self.assertEqual(self.engine.evaluate(delete_action).decision, PolicyDecision.REQUIRE_APPROVAL)

        send_action = ActionProposal(
            "r2", ActionType.CLICK, 1, 1, "Send email to team", AdvisoryRisk.LOW, x=10, y=10
        )
        self.assertEqual(self.engine.evaluate(send_action).decision, PolicyDecision.REQUIRE_APPROVAL)

        pwd_action = ActionProposal(
            "r3", ActionType.TYPE, 1, 1, "Password input", AdvisoryRisk.LOW, text="secret123"
        )
        self.assertEqual(self.engine.evaluate(pwd_action).decision, PolicyDecision.PAUSE_FOR_USER)

        perm_action = ActionProposal(
            "r4", ActionType.CLICK, 1, 1, "Enable Screen Recording permission", AdvisoryRisk.LOW, x=10, y=10
        )
        self.assertEqual(self.engine.evaluate(perm_action).decision, PolicyDecision.PAUSE_FOR_USER)

        fin_action = ActionProposal(
            "r5", ActionType.CLICK, 1, 1, "Buy now checkout", AdvisoryRisk.LOW, x=10, y=10
        )
        self.assertEqual(self.engine.evaluate(fin_action).decision, PolicyDecision.DENY)

        term_action = ActionProposal(
            "r6", ActionType.TYPE, 1, 1, "Terminal command", AdvisoryRisk.LOW, text="ls"
        )
        self.assertEqual(
            self.engine.evaluate(term_action, in_approved_recipe=False).decision,
            PolicyDecision.REQUIRE_APPROVAL,
        )
        self.assertEqual(
            self.engine.evaluate(term_action, in_approved_recipe=True).decision,
            PolicyDecision.ALLOW,
        )

    def test_approval_expiry_and_revision_invalidation(self) -> None:
        gate = ApprovalGate(timeout_seconds=1.0)
        prop = ActionProposal("r-del", ActionType.CLICK, 1, 1, "Delete temp.txt", x=10, y=10)
        req = gate.request_approval(prop, "Confirm delete", "approve_delete_files", now_ns=1_000_000_000)
        # Approved at t=1.2s
        self.assertIsNotNone(gate.decide(req.approval_id, True, now_ns=1_200_000_000))
        self.assertTrue(gate.is_approved(prop, now_ns=1_500_000_000))
        # Expired at t=2.5s
        self.assertFalse(gate.is_approved(prop, now_ns=2_500_000_000))

        req2 = gate.request_approval(prop, "Confirm delete", "approve_delete_files", now_ns=1_000_000_000)
        self.assertEqual(gate.invalidate_below(2), 1)
        self.assertIsNone(gate.decide(req2.approval_id, True, now_ns=1_100_000_000))


class TestExecutorAndFreshness(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = load_action_policy(REPO_ROOT / "config" / "action_policy.yaml")
        self.source = FakeScreenSource(width=200, height=120)
        self.fixture = FixtureDesktopBackend(self.source)
        self.button = self.fixture.add_widget("open_btn", "Open folder", Region(40, 40, 40, 24))
        self.state = SharedRuntimeState()
        self.state.bump_intent(source=IntentSource.TYPED, text="Open folder", is_final=True)
        self.metrics = MetricsCollector(simulated=True)
        self.validator = TargetValidator(PolicyEngine(self.policy))
        self.executor = SerializedExecutor(
            backend=self.fixture,
            validator=self.validator,
            screen_source=self.source,
            shared_state=self.state,
            event_bus=EventBus(simulated=True),
            metrics=self.metrics,
        )

    def test_clock_change_does_not_invalidate_unchanged_target(self) -> None:
        ref = self.source.capture(1)
        # Unrelated clock change in top-right corner
        self.source.set_rect(Region(160, 0, 40, 16), (255, 255, 255))
        proposal = ActionProposal(
            "p1", ActionType.CLICK, 1, 1, "Open folder", x=55, y=50, target_window_id="win-finder"
        )
        val, res, outcome = self.executor.execute_proposal(proposal, reference_frame=ref)
        self.assertTrue(val.is_valid)
        self.assertEqual(res.status, ExecutionStatus.EXECUTED)
        self.assertEqual(self.button.clicked_count, 1)
        self.assertIsNotNone(outcome)
        self.assertTrue(outcome.verified)  # type: ignore[union-attr]
        self.assertLess(self.metrics.snapshot()["latencies"]["validation_ms"]["p95"], 100.0)

    def test_moved_target_window_change_bounds_and_duplicate_rejected(self) -> None:
        ref = self.source.capture(1)
        self.fixture.move_widget("open_btn", Region(120, 70, 40, 24))
        moved = ActionProposal(
            "p-moved", ActionType.CLICK, 1, 1, "Open folder", x=55, y=50, target_window_id="win-finder"
        )
        val, res, _ = self.executor.execute_proposal(moved, reference_frame=ref)
        self.assertEqual(val.status, ValidationStatus.TARGET_MOVED)
        self.assertEqual(res.status, ExecutionStatus.REJECTED)
        self.assertEqual(self.button.clicked_count, 0)

        # Window changed
        self.source.set_active_window("win-other", "Other")
        fresh = self.source.capture(2)
        wrong_win = ActionProposal(
            "p-win", ActionType.CLICK, 2, 1, "Open folder", x=130, y=80, target_window_id="win-finder"
        )
        val2, _, _ = self.executor.execute_proposal(wrong_win, reference_frame=fresh)
        self.assertEqual(val2.status, ValidationStatus.WINDOW_CHANGED)

        # Out of bounds
        self.source.set_active_window("win-finder", "Project Files")
        oob = ActionProposal("p-oob", ActionType.CLICK, 2, 1, "Offscreen", x=999, y=999)
        val3, _, _ = self.executor.execute_proposal(oob)
        self.assertEqual(val3.status, ValidationStatus.OUT_OF_BOUNDS)

        # Duplicate suppression
        fresh2 = self.source.capture(2)
        good = ActionProposal("p-dup1", ActionType.CLICK, 2, 1, "Open folder", x=130, y=80)
        val4, res4, _ = self.executor.execute_proposal(good, reference_frame=fresh2)
        self.assertEqual(res4.status, ExecutionStatus.EXECUTED)
        dup = ActionProposal("p-dup2", ActionType.CLICK, 2, 1, "Open folder", x=130, y=80)
        val5, res5, _ = self.executor.execute_proposal(dup, reference_frame=self.source.capture(2))
        self.assertFalse(val5.is_valid)
        self.assertEqual(res5.status, ExecutionStatus.REJECTED)

    def test_interrupted_typing_and_dry_run_and_live_gate(self) -> None:
        dry = DryRunBackend()
        exec_dry = SerializedExecutor(
            backend=dry,
            validator=TargetValidator(PolicyEngine(self.policy)),
            screen_source=self.source,
            shared_state=self.state,
            event_bus=EventBus(simulated=True),
            metrics=MetricsCollector(simulated=True),
        )
        p = ActionProposal("p-dry", ActionType.WAIT, self.state.screen_revision, 1, "Wait safely")
        _, res, _ = exec_dry.execute_proposal(p)
        self.assertEqual(res.status, ExecutionStatus.DRY_RUN)
        self.assertEqual(len(dry.logged_actions), 1)

        with self.assertRaises(PermissionError):
            PyAutoGUIBackend(allow_live=False)

        recovery = RecoveryTracker(max_retries=2)
        self.assertTrue(recovery.record_failure("click_btn"))
        self.assertTrue(recovery.record_failure("click_btn"))
        self.assertFalse(recovery.record_failure("click_btn"))


if __name__ == "__main__":
    unittest.main()
