"""Single serialized input executor with dry-run default, fixture app, and gated PyAutoGUI.

Note on OS-level races:
Once a single OS input event (e.g., mouse click or keystroke) is submitted to the macOS
window server, it cannot be recalled mid-event. Reflex minimizes this window by:
1. Serializing all input through a single lock.
2. Taking a fresh observation immediately before dispatch.
3. Re-checking cancellation and intent revision right before invoking the OS backend.
4. Interrupting multi-character `type` sequences between characters on cancel.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Optional

from reflex.contracts.actions import (
    ActionProposal,
    ActionType,
    ExecutionResult,
    ExecutionStatus,
    ValidationResult,
    ValidationStatus,
)
from reflex.contracts.frames import FramePacket, Region
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.execution.outcome_verifier import OutcomeVerifier, VerificationOutcome
from reflex.execution.target_validator import TargetValidator
from reflex.perception.screen_capture import FakeScreenSource, ScreenSource
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.telemetry.metrics import MetricsCollector


class InputBackend(ABC):
    """Abstract desktop input backend."""

    is_live: bool = False

    @abstractmethod
    def execute(
        self,
        proposal: ActionProposal,
        is_cancelled: Callable[[], bool],
    ) -> str:
        """Perform the structured action and return a human-readable message."""


class DryRunBackend(InputBackend):
    """Safe default backend that records proposed actions without touching OS input."""

    is_live = False

    def __init__(self) -> None:
        self.logged_actions: list[ActionProposal] = []

    def execute(self, proposal: ActionProposal, is_cancelled: Callable[[], bool]) -> str:
        if is_cancelled():
            raise InterruptedError("Cancelled before dry-run dispatch")
        self.logged_actions.append(proposal)
        return f"dry_run:{proposal.action.value}:{proposal.target_description}"


@dataclass
class FixtureWidget:
    widget_id: str
    label: str
    region: Region
    clicked_count: int = 0
    on_click: Optional[Callable[[], None]] = None


class FixtureDesktopBackend(InputBackend):
    """Controlled fixture desktop app with moving buttons, dialogs, and file items."""

    is_live = False

    def __init__(self, screen_source: FakeScreenSource) -> None:
        self.screen_source = screen_source
        self.widgets: dict[str, FixtureWidget] = {}
        self.files: dict[str, str] = {}
        self.typed_text: list[str] = []
        self.events: list[str] = []
        self._base_rgb = (24, 30, 42)
        self.redraw()

    def add_widget(
        self,
        widget_id: str,
        label: str,
        region: Region,
        on_click: Optional[Callable[[], None]] = None,
    ) -> FixtureWidget:
        w = FixtureWidget(widget_id=widget_id, label=label, region=region, on_click=on_click)
        self.widgets[widget_id] = w
        self.redraw()
        return w

    def move_widget(self, widget_id: str, new_region: Region) -> None:
        self.widgets[widget_id].region = new_region
        self.redraw()

    def redraw(self) -> None:
        self.screen_source.reset_canvas(self._base_rgb)
        for idx, widget in enumerate(self.widgets.values()):
            color = (70 + (idx * 45) % 160, 130, 220)
            self.screen_source.set_rect(widget.region, color)

    def execute(self, proposal: ActionProposal, is_cancelled: Callable[[], bool]) -> str:
        if is_cancelled():
            raise InterruptedError("Cancelled before fixture execution")
        if proposal.action in (ActionType.CLICK, ActionType.DOUBLE_CLICK):
            assert proposal.x is not None and proposal.y is not None
            for w in self.widgets.values():
                if w.region.contains(proposal.x, proposal.y):
                    w.clicked_count += 1
                    self.events.append(f"{proposal.action.value}:{w.widget_id}")
                    if w.on_click is not None:
                        w.on_click()
                    # Mutate canvas visually to represent real outcome feedback
                    self.screen_source.set_rect(w.region, (80, 210, 140))
                    return f"clicked:{w.widget_id}"
            self.events.append(f"miss:({proposal.x},{proposal.y})")
            return f"clicked_empty:({proposal.x},{proposal.y})"

        if proposal.action == ActionType.TYPE:
            assert proposal.text is not None
            written: list[str] = []
            for ch in proposal.text:
                if is_cancelled():
                    self.typed_text.append("".join(written))
                    raise InterruptedError(f"Typing interrupted after {len(written)} chars")
                written.append(ch)
            text = "".join(written)
            self.typed_text.append(text)
            self.events.append(f"type:{text}")
            return f"typed:{len(text)} chars"

        if proposal.action == ActionType.WAIT:
            if proposal.wait_ms > 0:
                time.sleep(min(proposal.wait_ms / 1000.0, 0.05))
            return "waited"

        self.events.append(proposal.action.value)
        return f"fixture:{proposal.action.value}"


class PyAutoGUIBackend(InputBackend):
    """Real macOS/desktop input backend gated behind explicit user activation."""

    is_live = True

    def __init__(self, *, allow_live: bool = False) -> None:
        if not allow_live:
            raise PermissionError(
                "Real desktop execution requires explicit activation (allow_live=True)."
            )
        self._pyautogui: Optional[object] = None

    def _ensure_pyautogui(self) -> object:
        if self._pyautogui is not None:
            return self._pyautogui
        try:
            import pyautogui  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "PyAutoGUI is not installed (install with `pip install -e .[execution]`)."
            ) from exc
        pyautogui.FAILSAFE = True
        self._pyautogui = pyautogui
        return pyautogui

    def execute(self, proposal: ActionProposal, is_cancelled: Callable[[], bool]) -> str:
        pg = self._ensure_pyautogui()
        if is_cancelled():
            raise InterruptedError("Cancelled before OS dispatch")

        if proposal.action == ActionType.CLICK and proposal.x is not None and proposal.y is not None:
            getattr(pg, "click")(proposal.x, proposal.y)
            return f"click({proposal.x},{proposal.y})"
        if (
            proposal.action == ActionType.DOUBLE_CLICK
            and proposal.x is not None
            and proposal.y is not None
        ):
            getattr(pg, "doubleClick")(proposal.x, proposal.y)
            return f"doubleClick({proposal.x},{proposal.y})"
        if proposal.action == ActionType.TYPE and proposal.text is not None:
            for ch in proposal.text:
                if is_cancelled():
                    raise InterruptedError("Typing interrupted mid-sequence")
                getattr(pg, "write")(ch)
            return f"type({len(proposal.text)} chars)"
        if proposal.action == ActionType.SCROLL:
            getattr(pg, "scroll")(proposal.scroll_dy)
            return f"scroll({proposal.scroll_dy})"
        if proposal.action == ActionType.KEYPRESS and proposal.key:
            getattr(pg, "press")(proposal.key)
            return f"press({proposal.key})"
        if proposal.action == ActionType.HOTKEY and proposal.keys:
            getattr(pg, "hotkey")(*proposal.keys)
            return f"hotkey({proposal.keys})"
        if proposal.action == ActionType.WAIT:
            time.sleep(min(proposal.wait_ms / 1000.0, 2.0))
            return "wait"
        return "noop"


class SerializedExecutor:
    """Single serialized executor enforcing fresh observation, policy, and cancellation."""

    def __init__(
        self,
        *,
        backend: InputBackend,
        validator: TargetValidator,
        screen_source: ScreenSource,
        shared_state: SharedRuntimeState,
        event_bus: EventBus,
        metrics: MetricsCollector,
        verifier: Optional[OutcomeVerifier] = None,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.backend = backend
        self.validator = validator
        self.screen_source = screen_source
        self.state = shared_state
        self.event_bus = event_bus
        self.metrics = metrics
        self.verifier = verifier or OutcomeVerifier()
        self._clock_ns = clock_ns
        self._exec_lock = threading.Lock()

    def execute_proposal(
        self,
        proposal: ActionProposal,
        *,
        reference_frame: Optional[FramePacket] = None,
        in_scope: bool = True,
        in_approved_recipe: bool = False,
        target_region: Optional[Region] = None,
        verify_predicate: Optional[Callable[[], tuple[bool, str]]] = None,
    ) -> tuple[ValidationResult, ExecutionResult, Optional[VerificationOutcome]]:
        with self._exec_lock:
            val_start_ns = self._clock_ns()
            fresh_frame = self.screen_source.capture(self.state.screen_revision)
            validation = self.validator.validate(
                proposal,
                current_intent_revision=self.state.intent_revision,
                paused=self.state.paused,
                stopped=self.state.stopped,
                current_frame=fresh_frame,
                reference_frame=reference_frame,
                in_scope=in_scope,
                in_approved_recipe=in_approved_recipe,
                target_region=target_region,
            )
            val_ms = (self._clock_ns() - val_start_ns) / 1_000_000.0
            self.metrics.record_latency("validation_ms", val_ms)

            if not validation.is_valid:
                self.metrics.inc("stale_proposals_rejected")
                self.event_bus.emit(
                    "action_rejected",
                    EventCategory.VALIDATION,
                    severity=EventSeverity.WARNING,
                    request_id=proposal.request_id,
                    intent_revision=self.state.intent_revision,
                    screen_revision=fresh_frame.metadata.screen_revision,
                    payload=validation.to_dict(),
                )
                return (
                    validation,
                    ExecutionResult(
                        request_id=proposal.request_id,
                        status=ExecutionStatus.REJECTED,
                        action=proposal.action,
                        started_monotonic_ns=val_start_ns,
                        finished_monotonic_ns=self._clock_ns(),
                        message=validation.reason,
                    ),
                    None,
                )

            def _is_cancelled() -> bool:
                return (
                    self.state.paused
                    or self.state.stopped
                    or proposal.intent_revision != self.state.intent_revision
                )

            exec_start_ns = self._clock_ns()
            if _is_cancelled():
                self.metrics.inc("stale_proposals_rejected")
                return (
                    validation,
                    ExecutionResult(
                        request_id=proposal.request_id,
                        status=ExecutionStatus.CANCELLED,
                        action=proposal.action,
                        started_monotonic_ns=exec_start_ns,
                        finished_monotonic_ns=self._clock_ns(),
                        message="Cancelled immediately prior to dispatch",
                    ),
                    None,
                )

            try:
                msg = self.backend.execute(proposal, _is_cancelled)
                status = ExecutionStatus.EXECUTED if self.backend.is_live or isinstance(self.backend, FixtureDesktopBackend) else ExecutionStatus.DRY_RUN
                error = None
            except InterruptedError as exc:
                msg = str(exc)
                status = ExecutionStatus.CANCELLED
                error = str(exc)
            except Exception as exc:  # noqa: BLE001
                msg = "Execution failed"
                status = ExecutionStatus.FAILED
                error = str(exc)

            exec_end_ns = self._clock_ns()
            self.metrics.record_latency("execution_ms", (exec_end_ns - exec_start_ns) / 1_000_000.0)
            result = ExecutionResult(
                request_id=proposal.request_id,
                status=status,
                action=proposal.action,
                started_monotonic_ns=exec_start_ns,
                finished_monotonic_ns=exec_end_ns,
                message=msg,
                reversible=proposal.action == ActionType.TYPE,
                error=error,
            )

            outcome: Optional[VerificationOutcome] = None
            if status == ExecutionStatus.EXECUTED:
                self.validator.mark_executed(proposal, now_ns=exec_end_ns)
                self.metrics.inc("actions_executed")
                after_frame = self.screen_source.capture(self.state.screen_revision)
                outcome = self.verifier.verify(
                    proposal, fresh_frame, after_frame, predicate=verify_predicate
                )
            elif status == ExecutionStatus.DRY_RUN:
                self.validator.mark_executed(proposal, now_ns=exec_end_ns)
                self.metrics.inc("actions_dry_run")
            elif status == ExecutionStatus.FAILED:
                self.metrics.inc("actions_failed")

            self.event_bus.emit(
                "action_executed" if status in (ExecutionStatus.EXECUTED, ExecutionStatus.DRY_RUN) else "action_failed",
                EventCategory.EXECUTION,
                severity=EventSeverity.INFO if error is None else EventSeverity.ERROR,
                request_id=proposal.request_id,
                intent_revision=proposal.intent_revision,
                screen_revision=fresh_frame.metadata.screen_revision,
                payload={
                    "status": status.value,
                    "action": proposal.action.value,
                    "message": msg,
                    "verified": None if outcome is None else outcome.verified,
                },
            )
            return validation, result, outcome
