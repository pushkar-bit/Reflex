"""Phase 7 tests: five-file rename workflow, takeover, restart recovery, corruption, recipes."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from reflex.contracts import (
    ActionProposal,
    ActionType,
    IntentSource,
    Recipe,
    RecipeStep,
    StepStatus,
    TaskCheckpoint,
    TaskStatus,
    TaskStep,
)
from reflex.execution import ApprovalGate
from reflex.runtime import AgentState, EventBus, SharedRuntimeState, StateMachine
from reflex.tasks import (
    CURRENT_SCHEMA_VERSION,
    ActionHistoryStore,
    CheckpointManager,
    HumanTakeoverController,
    RecipeManager,
    RecipePermissionError,
    RecipeRunner,
    ReflexDatabase,
)
from reflex.telemetry import MetricsCollector


class TestCheckpointsTakeoverAndRecipes(unittest.TestCase):
    def test_five_file_rename_takeover_resume_and_recipe_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "reflex.sqlite3"
            db = ReflexDatabase(db_path)
            self.assertEqual(db.schema_version(), CURRENT_SCHEMA_VERSION)
            cp_mgr = CheckpointManager(db)
            history = ActionHistoryStore(db)
            recipes = RecipeManager(db)

            state = SharedRuntimeState()
            state.bump_intent(source=IntentSource.TYPED, text="Rename five files", is_final=True)
            sm = StateMachine(initial_state=AgentState.EXECUTING)
            bus = EventBus()
            metrics = MetricsCollector(simulated=True)
            gate = ApprovalGate()
            takeover = HumanTakeoverController(
                shared_state=state, state_machine=sm, event_bus=bus, approval_gate=gate
            )

            files = [f"draft_{i}.txt" for i in range(1, 6)]
            steps = tuple(TaskStep(f"s{i}", f"Rename draft_{i}.txt") for i in range(1, 6))
            cp = TaskCheckpoint("task-rename", "Rename five files", 1, TaskStatus.ACTIVE, steps, 100)
            cp_mgr.save(cp)

            # Complete first 3 files with observed evidence
            for i in range(1, 4):
                old = f"draft_{i}.txt"
                new = f"final_{i}.txt"
                files[i - 1] = new
                takeover.mark_agent_input(50)
                self.assertFalse(takeover.observe_input_event("mouse_move", origin_is_agent=True))
                takeover.end_agent_input()
                cp = cp_mgr.mark_step_verified(cp, f"s{i}", evidence=f"observed:{new}")
                history.record("file_renamed", {"old": old, "new": new}, task_id=cp.task_id, reversible=True, undo_label=f"Rename back to {old}")

            # User manually intervenes during task
            pending = gate.request_approval(
                ActionProposal("p4", ActionType.CLICK, 1, 1, "Rename draft_4", x=10, y=10),
                "Confirm",
                "rule",
            )
            self.assertTrue(takeover.observe_input_event("mouse_click", origin_is_agent=False))
            self.assertTrue(state.paused)
            self.assertEqual(sm.state, AgentState.PAUSED)
            # Old approvals invalidated on takeover
            self.assertIsNone(gate.decide(pending.approval_id, True))

            # User changes goal for remaining files while keeping first 3 completed
            cp = cp_mgr.reconcile_goal_update(
                cp,
                new_goal="Rename remaining files with prefix doc_",
                new_intent_revision=2,
                remaining_steps=(
                    TaskStep("s4", "Rename draft_4.txt to doc_4.txt"),
                    TaskStep("s5", "Rename draft_5.txt to doc_5.txt"),
                ),
            )
            self.assertEqual(len(cp.completed_steps), 3)

            # Simulate restart recovery from SQLite
            db.close()
            db2 = ReflexDatabase(db_path)
            cp_loaded = CheckpointManager(db2).load("task-rename")
            self.assertIsNotNone(cp_loaded)
            self.assertEqual(len(cp_loaded.completed_steps), 3)  # type: ignore[union-attr]
            self.assertEqual(cp_loaded.next_step.step_id, "s4")  # type: ignore[union-attr]

            # Resume after fresh re-observation
            reobserved = []
            self.assertTrue(takeover.resume_after_reobserve(lambda: reobserved.append(True)))
            self.assertEqual(reobserved, [True])
            self.assertEqual(sm.state, AgentState.PLANNING)

            # Complete remaining 2 steps
            cp_mgr2 = CheckpointManager(db2)
            for i in (4, 5):
                files[i - 1] = f"doc_{i}.txt"
                cp_loaded = cp_mgr2.mark_step_verified(cp_loaded, f"s{i}", evidence=f"observed:doc_{i}.txt")  # type: ignore[arg-type]
            self.assertEqual(cp_loaded.status, TaskStatus.COMPLETED)

            # Save workflow as a recipe — unapproved recipe MUST NOT execute
            recipe = Recipe(
                recipe_id="rec-rename",
                name="rename_batch",
                preconditions=("folder_exists",),
                steps=(
                    RecipeStep("r1", "rename", "Rename batch", {"prefix": "doc_"}, verification_check="files_present"),
                ),
                allowed_apps=("Finder",),
                verification_checks=("files_present",),
                approved=False,
            )
            saved = RecipeManager(db2).save(recipe, user_approved=False)
            runner = RecipeRunner(bus, metrics)
            with self.assertRaises(RecipePermissionError):
                runner.run(
                    saved,
                    precondition_checks={"folder_exists": lambda: True},
                    step_executor=lambda a, p: (True, "ok"),
                )

            # Approve recipe explicitly and run locally with 0 model calls
            approved = RecipeManager(db2).set_approved(saved.recipe_id, True)
            assert approved is not None
            run_ok = runner.run(
                approved,
                precondition_checks={"folder_exists": lambda: True},
                step_executor=lambda a, p: (True, "renamed"),
                verify_checks={"files_present": lambda: True},
                allowed_scope_apps=("Finder",),
            )
            self.assertTrue(run_ok.completed)
            self.assertEqual(run_ok.model_calls, 0)

            # Permission expansion rejected
            with self.assertRaises(RecipePermissionError):
                runner.run(
                    approved,
                    precondition_checks={"folder_exists": lambda: True},
                    step_executor=lambda a, p: (True, "ok"),
                    allowed_scope_apps=("Notes",),
                )

            # Mismatch triggers pause_and_replan
            mismatch = runner.run(
                approved,
                precondition_checks={"folder_exists": lambda: False},
                step_executor=lambda a, p: (True, "ok"),
            )
            self.assertFalse(mismatch.completed)
            self.assertEqual(mismatch.status, "pause_and_replan")

            # History redacts secrets and tracks reversibility honestly
            history2 = ActionHistoryStore(db2)
            history2.record("send_email", {"api_key": "sk-secret", "to": "a@b.com"}, reversible=False)
            entries = history2.recent(10)
            self.assertEqual(entries[-1].payload["api_key"], "[REDACTED]")
            self.assertFalse(entries[-1].reversible)
            self.assertIsNone(entries[-1].undo_label)
            db2.close()

    def test_corrupt_sqlite_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_db = Path(tmpdir) / "corrupt.sqlite3"
            bad_db.write_bytes(b"not a valid sqlite database file!!!")
            db = ReflexDatabase(bad_db)
            self.assertTrue(db.recovered_from_corruption)
            self.assertEqual(db.schema_version(), CURRENT_SCHEMA_VERSION)
            backups = list(Path(tmpdir).glob("corrupt.sqlite3.corrupt.*"))
            self.assertEqual(len(backups), 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
