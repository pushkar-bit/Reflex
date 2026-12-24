"""Persistent task checkpoint manager with verification gating and goal reconciliation."""

from __future__ import annotations

import json
from typing import Optional, Sequence

from reflex.contracts.tasks import StepStatus, TaskCheckpoint, TaskStatus, TaskStep
from reflex.contracts.time import monotonic_ns
from reflex.tasks.storage import ReflexDatabase


class CheckpointManager:
    """Manages SQLite-backed task checkpoints, verified progress, and safe resumption."""

    def __init__(self, db: ReflexDatabase) -> None:
        self.db = db

    def save(self, checkpoint: TaskCheckpoint) -> None:
        payload = self.db.dump_json(checkpoint.to_dict())
        with self.db.lock:
            self.db.connection.execute(
                """
                INSERT INTO checkpoints (task_id, schema_version, status, intent_revision, updated_monotonic_ns, payload_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    schema_version=excluded.schema_version,
                    status=excluded.status,
                    intent_revision=excluded.intent_revision,
                    updated_monotonic_ns=excluded.updated_monotonic_ns,
                    payload_json=excluded.payload_json
                """,
                (
                    checkpoint.task_id,
                    checkpoint.schema_version,
                    checkpoint.status.value,
                    checkpoint.intent_revision,
                    checkpoint.updated_monotonic_ns,
                    payload,
                ),
            )
            self.db.connection.commit()

    def load(self, task_id: str) -> Optional[TaskCheckpoint]:
        with self.db.lock:
            row = self.db.connection.execute(
                "SELECT payload_json FROM checkpoints WHERE task_id = ?", (task_id,)
            ).fetchone()
        if row is None:
            return None
        return TaskCheckpoint.from_dict(json.loads(str(row["payload_json"])))

    def list_all(self) -> list[TaskCheckpoint]:
        with self.db.lock:
            rows = self.db.connection.execute(
                "SELECT payload_json FROM checkpoints ORDER BY updated_monotonic_ns DESC"
            ).fetchall()
        return [TaskCheckpoint.from_dict(json.loads(str(r["payload_json"]))) for r in rows]

    def mark_step_verified(
        self,
        checkpoint: TaskCheckpoint,
        step_id: str,
        evidence: str,
        *,
        verified_ns: Optional[int] = None,
    ) -> TaskCheckpoint:
        if not evidence.strip():
            raise ValueError("Cannot mark step COMPLETED without observed evidence")
        ts = monotonic_ns() if verified_ns is None else verified_ns
        new_steps: list[TaskStep] = []
        found = False
        for step in checkpoint.steps:
            if step.step_id == step_id:
                found = True
                new_steps.append(
                    TaskStep(
                        step_id=step.step_id,
                        description=step.description,
                        status=StepStatus.COMPLETED,
                        evidence=evidence,
                        target_identifier=step.target_identifier,
                        verified_monotonic_ns=ts,
                    )
                )
            else:
                new_steps.append(step)
        if not found:
            raise KeyError(f"Step '{step_id}' not found in checkpoint '{checkpoint.task_id}'")
        all_done = all(s.status in (StepStatus.COMPLETED, StepStatus.SKIPPED) for s in new_steps)
        updated = TaskCheckpoint(
            task_id=checkpoint.task_id,
            goal=checkpoint.goal,
            intent_revision=checkpoint.intent_revision,
            status=TaskStatus.COMPLETED if all_done else checkpoint.status,
            steps=tuple(new_steps),
            updated_monotonic_ns=ts,
            schema_version=checkpoint.schema_version,
            approval_required_step_id=None,
            failure_history=checkpoint.failure_history,
            recovery_notes=checkpoint.recovery_notes,
        )
        self.save(updated)
        return updated

    def record_failure(
        self, checkpoint: TaskCheckpoint, step_id: str, reason: str
    ) -> TaskCheckpoint:
        ts = monotonic_ns()
        new_steps = tuple(
            TaskStep(
                step_id=s.step_id,
                description=s.description,
                status=StepStatus.FAILED if s.step_id == step_id else s.status,
                evidence=reason if s.step_id == step_id else s.evidence,
                target_identifier=s.target_identifier,
                verified_monotonic_ns=s.verified_monotonic_ns,
            )
            for s in checkpoint.steps
        )
        updated = TaskCheckpoint(
            task_id=checkpoint.task_id,
            goal=checkpoint.goal,
            intent_revision=checkpoint.intent_revision,
            status=TaskStatus.RECOVERING,
            steps=new_steps,
            updated_monotonic_ns=ts,
            schema_version=checkpoint.schema_version,
            approval_required_step_id=None,
            failure_history=checkpoint.failure_history + (f"{step_id}:{reason}",),
            recovery_notes=reason,
        )
        self.save(updated)
        return updated

    def reconcile_goal_update(
        self,
        checkpoint: TaskCheckpoint,
        *,
        new_goal: str,
        new_intent_revision: int,
        remaining_steps: Sequence[TaskStep],
    ) -> TaskCheckpoint:
        """Preserve already-verified completed steps, clear old approvals, replace remaining."""
        completed = [s for s in checkpoint.steps if s.status == StepStatus.COMPLETED]
        completed_ids = {s.step_id for s in completed}
        merged = completed + [s for s in remaining_steps if s.step_id not in completed_ids]
        updated = TaskCheckpoint(
            task_id=checkpoint.task_id,
            goal=new_goal,
            intent_revision=new_intent_revision,
            status=TaskStatus.ACTIVE,
            steps=tuple(merged),
            updated_monotonic_ns=monotonic_ns(),
            schema_version=checkpoint.schema_version,
            approval_required_step_id=None,  # Old approvals never carry across goal changes
            failure_history=checkpoint.failure_history,
            recovery_notes=f"Goal updated at intent rev {new_intent_revision}",
        )
        self.save(updated)
        return updated
