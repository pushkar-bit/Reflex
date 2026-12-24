"""Reusable local recipe storage, approval gate, and deterministic fast-lane runner (FR-11)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Sequence

from reflex.contracts.tasks import Recipe
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.runtime.event_bus import EventBus
from reflex.tasks.storage import ReflexDatabase
from reflex.telemetry.metrics import MetricsCollector


class RecipePermissionError(PermissionError):
    """Raised when attempting to run an unapproved recipe or expand permissions."""


@dataclass(frozen=True)
class RecipeRunResult:
    recipe_id: str
    completed: bool
    executed_steps: int
    model_calls: int
    status: str  # completed | paused_and_replan | paused | aborted
    reason: str


class RecipeManager:
    """SQLite-backed CRUD for inspectable local recipes requiring explicit approval."""

    def __init__(self, db: ReflexDatabase) -> None:
        self.db = db

    def save(self, recipe: Recipe, *, user_approved: bool = False) -> Recipe:
        approved = bool(recipe.approved and user_approved)
        stored = Recipe(
            recipe_id=recipe.recipe_id,
            name=recipe.name,
            preconditions=recipe.preconditions,
            steps=recipe.steps,
            allowed_apps=recipe.allowed_apps,
            verification_checks=recipe.verification_checks,
            on_mismatch=recipe.on_mismatch,
            approved=approved,
            schema_version=recipe.schema_version,
        )
        payload = self.db.dump_json(stored.to_dict())
        with self.db.lock:
            self.db.connection.execute(
                """
                INSERT INTO recipes (recipe_id, name, approved, schema_version, payload_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(recipe_id) DO UPDATE SET
                    name=excluded.name,
                    approved=excluded.approved,
                    schema_version=excluded.schema_version,
                    payload_json=excluded.payload_json
                """,
                (
                    stored.recipe_id,
                    stored.name,
                    1 if stored.approved else 0,
                    stored.schema_version,
                    payload,
                ),
            )
            self.db.connection.commit()
        return stored

    def set_approved(self, recipe_id: str, approved: bool) -> Optional[Recipe]:
        existing = self.get(recipe_id)
        if existing is None:
            return None
        return self.save(
            Recipe(
                recipe_id=existing.recipe_id,
                name=existing.name,
                preconditions=existing.preconditions,
                steps=existing.steps,
                allowed_apps=existing.allowed_apps,
                verification_checks=existing.verification_checks,
                on_mismatch=existing.on_mismatch,
                approved=approved,
                schema_version=existing.schema_version,
            ),
            user_approved=approved,
        )

    def get(self, recipe_id: str) -> Optional[Recipe]:
        with self.db.lock:
            row = self.db.connection.execute(
                "SELECT payload_json FROM recipes WHERE recipe_id = ?", (recipe_id,)
            ).fetchone()
        if row is None:
            return None
        return Recipe.from_dict(json.loads(str(row["payload_json"])))

    def list_all(self) -> list[Recipe]:
        with self.db.lock:
            rows = self.db.connection.execute(
                "SELECT payload_json FROM recipes ORDER BY name ASC"
            ).fetchall()
        return [Recipe.from_dict(json.loads(str(r["payload_json"]))) for r in rows]

    def delete(self, recipe_id: str) -> bool:
        with self.db.lock:
            cur = self.db.connection.execute(
                "DELETE FROM recipes WHERE recipe_id = ?", (recipe_id,)
            )
            self.db.connection.commit()
            return cur.rowcount > 0


class RecipeRunner:
    """Executes approved recipes locally with preconditions, verification, and mismatch fallback."""

    def __init__(
        self,
        event_bus: EventBus,
        metrics: MetricsCollector,
    ) -> None:
        self.event_bus = event_bus
        self.metrics = metrics

    def run(
        self,
        recipe: Recipe,
        *,
        precondition_checks: Mapping[str, Callable[[], bool]],
        step_executor: Callable[[str, Mapping[str, object]], tuple[bool, str]],
        verify_checks: Optional[Mapping[str, Callable[[], bool]]] = None,
        allowed_scope_apps: Optional[Sequence[str]] = None,
    ) -> RecipeRunResult:
        if not recipe.approved:
            raise RecipePermissionError(
                f"Recipe '{recipe.name}' is not approved. Explicit user approval is required."
            )

        if allowed_scope_apps is not None and recipe.allowed_apps:
            disallowed = set(recipe.allowed_apps) - set(allowed_scope_apps)
            if disallowed:
                raise RecipePermissionError(
                    f"Recipe '{recipe.name}' requests apps outside current scope: {sorted(disallowed)}"
                )

        # Verify preconditions locally without invoking the model.
        for pre in recipe.preconditions:
            checker = precondition_checks.get(pre)
            if checker is None or not checker():
                self.event_bus.emit(
                    "recipe_mismatch",
                    EventCategory.RECIPE,
                    severity=EventSeverity.WARNING,
                    payload={"recipe": recipe.name, "failed_precondition": pre},
                )
                return RecipeRunResult(
                    recipe_id=recipe.recipe_id,
                    completed=False,
                    executed_steps=0,
                    model_calls=0,
                    status=recipe.on_mismatch,
                    reason=f"Precondition failed: {pre}",
                )

        executed = 0
        verifiers = verify_checks or {}
        for step in recipe.steps:
            ok, msg = step_executor(step.action, step.parameters)
            if not ok:
                return RecipeRunResult(
                    recipe_id=recipe.recipe_id,
                    completed=False,
                    executed_steps=executed,
                    model_calls=0,
                    status=recipe.on_mismatch,
                    reason=f"Step '{step.step_id}' failed: {msg}",
                )
            executed += 1
            self.metrics.inc("recipe_steps_executed")
            if step.verification_check:
                vfn = verifiers.get(step.verification_check)
                if vfn is None or not vfn():
                    return RecipeRunResult(
                        recipe_id=recipe.recipe_id,
                        completed=False,
                        executed_steps=executed,
                        model_calls=0,
                        status=recipe.on_mismatch,
                        reason=f"Step verification failed: {step.verification_check}",
                    )

        for vcheck in recipe.verification_checks:
            vfn = verifiers.get(vcheck)
            if vfn is None or not vfn():
                return RecipeRunResult(
                    recipe_id=recipe.recipe_id,
                    completed=False,
                    executed_steps=executed,
                    model_calls=0,
                    status=recipe.on_mismatch,
                    reason=f"Final verification failed: {vcheck}",
                )

        self.event_bus.emit(
            "recipe_completed",
            EventCategory.RECIPE,
            payload={"recipe": recipe.name, "executed_steps": executed, "model_calls": 0},
        )
        return RecipeRunResult(
            recipe_id=recipe.recipe_id,
            completed=True,
            executed_steps=executed,
            model_calls=0,
            status="completed",
            reason="All recipe steps and checks verified locally",
        )
