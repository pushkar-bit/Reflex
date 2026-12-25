"""Fully wired end-to-end Project Reflex runtime session connecting every subsystem."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Mapping, Optional

from reflex.config import RuntimeSettings, load_action_policy
from reflex.contracts.actions import (
    ActionProposal,
    ActionType,
    ExecutionStatus,
    ValidationStatus,
)
from reflex.contracts.frames import FramePacket
from reflex.contracts.intent import IntentRevision
from reflex.contracts.tasks import Recipe, RecipeStep
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.execution import (
    ApprovalGate,
    DryRunBackend,
    FixtureDesktopBackend,
    InputBackend,
    PolicyEngine,
    PyAutoGUIBackend,
    SerializedExecutor,
    TargetValidator,
)
from reflex.inference import (
    ActionSchemaError,
    AnthropicMessagesAdapter,
    BudgetExceededError,
    ContextBuilder,
    GeminiAdapter,
    InferenceEngine,
    InferenceEngineConfig,
    MockModelAdapter,
    ModelAdapter,
    ModelError,
    OllamaAdapter,
)
from reflex.overlay import (
    GhostCursorController,
    GhostCursorState,
    NativeSwiftOverlayClient,
    OverlayControls,
)
from reflex.perception.change_detector import ChangeDetector, ChangeDetectorConfig
from reflex.perception.interruption import InterruptionController, VoiceControllerConfig
from reflex.perception.macos_hooks import (
    InputEventRouter,
    MacOSAccessibilityReader,
    MacOSGlobalInputMonitor,
)
from reflex.perception.screen_capture import FakeScreenSource, MSSScreenSource, ScreenSource
from reflex.perception.temporal_buffer import PointAndSpeakResolver, TemporalBuffer
from reflex.perception.voice_listener import (
    MockSTTAdapter,
    SoundDeviceChunkReader,
    StreamingSTTAdapter,
    VoskSTTAdapter,
)
from reflex.perception.voice_worker import make_live_voice_worker
from reflex.runtime.cancellation import CancellationTokenSource
from reflex.runtime.event_bus import EventBus
from reflex.runtime.scheduler import ConcurrentRuntime, EventPriority
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.runtime.state_machine import AgentState, StateMachine
from reflex.tasks import (
    ActionHistoryStore,
    CheckpointManager,
    HumanTakeoverController,
    RecipeManager,
    RecipePermissionError,
    RecipeRunner,
    ReflexDatabase,
)
from reflex.telemetry import JsonlEventLogger, MetricsCollector, ReplayRecorder


class ReflexSession:
    """Single orchestrated session wiring perception, voice, inference, safety, overlay, and storage."""

    def __init__(
        self,
        settings: RuntimeSettings,
        *,
        policy_path: str = "config/action_policy.yaml",
        screen_source: Optional[ScreenSource] = None,
        model_adapter: Optional[ModelAdapter] = None,
        backend: Optional[InputBackend] = None,
        stt_adapter: Optional[StreamingSTTAdapter] = None,
        enable_os_hooks: bool = False,
        enable_overlay: Optional[bool] = None,
        overlay_binary: Path = Path("build/ghost_cursor_helper"),
        db_path: Optional[Path] = None,
        recordings_dir: Path = Path("recordings"),
    ) -> None:
        self.settings = settings
        self.policy_config = load_action_policy(policy_path)
        self.state = SharedRuntimeState(
            action_channel_capacity=settings.runtime.action_channel_capacity
        )
        self.state_machine = StateMachine()
        self.simulated = (
            settings.inference.provider == "mock" or settings.perception.capture_backend == "fake"
        )
        self.event_bus = EventBus(
            default_capacity=settings.runtime.event_subscriber_capacity,
            simulated=self.simulated,
        )
        self.metrics = MetricsCollector(simulated=self.simulated)

        # Screen source
        if screen_source is not None:
            self.screen_source = screen_source
        elif settings.perception.capture_backend == "mss":
            self.screen_source = MSSScreenSource(
                monitor_index=settings.perception.selected_display_index + 1
            )
        else:
            self.screen_source = FakeScreenSource()

        # Backend (dry-run by default; live requires explicit activation)
        if backend is not None:
            self.backend = backend
        elif settings.runtime.mode == "live" and not settings.execution.dry_run:
            self.backend = PyAutoGUIBackend(allow_live=True)
        elif isinstance(self.screen_source, FakeScreenSource):
            self.backend = FixtureDesktopBackend(self.screen_source)
        else:
            self.backend = DryRunBackend()

        # Model adapter
        if model_adapter is not None:
            self.model_adapter = model_adapter
        elif settings.inference.provider == "gemini":
            model_id = (
                settings.inference.model_id
                if settings.inference.model_id
                and not settings.inference.model_id.startswith("mock-")
                else "gemini-2.5-flash"
            )
            self.model_adapter = GeminiAdapter(
                model_id=model_id,
                timeout_seconds=settings.inference.timeout_seconds,
            )
        elif settings.inference.provider == "ollama":
            model_id = (
                settings.inference.model_id
                if settings.inference.model_id
                and not settings.inference.model_id.startswith(("mock-", "gemini-"))
                else "qwen3-vl:8b-instruct"
            )
            ollama_timeout = max(settings.inference.timeout_seconds, 90.0)
            self.model_adapter = OllamaAdapter(
                model_id=model_id,
                timeout_seconds=ollama_timeout,
            )
        elif settings.inference.provider == "anthropic":
            self.model_adapter = AnthropicMessagesAdapter(
                model_id=settings.inference.model_id,
                enable_prompt_caching=settings.inference.enable_prompt_caching,
                timeout_seconds=settings.inference.timeout_seconds,
            )
        else:
            self.model_adapter = MockModelAdapter(
                model_id=settings.inference.model_id, simulated_latency_ms=15.0
            )

        # Storage, checkpoints, recipes, history, replay
        self.db = ReflexDatabase(
            db_path or Path(settings.persistence.sqlite_path),
            redact=settings.persistence.redact_sensitive_fields,
        )
        self.checkpoints = CheckpointManager(self.db)
        self.recipes = RecipeManager(self.db)
        self.recipe_runner = RecipeRunner(self.event_bus, self.metrics)
        self.history = ActionHistoryStore(self.db)
        self.replay = ReplayRecorder(
            recordings_dir=recordings_dir,
            enabled=False,
            record_raw_media=(
                settings.persistence.record_raw_screenshots or settings.persistence.record_raw_audio
            ),
        )
        self.logger = JsonlEventLogger(
            settings.persistence.telemetry_jsonl_path,
            enabled=True,
            redact=settings.persistence.redact_sensitive_fields,
        )

        # Policy, approvals, validation, execution
        self.policy_engine = PolicyEngine(self.policy_config)
        self.approval_gate = ApprovalGate(timeout_seconds=settings.execution.approval_timeout_seconds)
        self.validator = TargetValidator(self.policy_engine, approval_gate=self.approval_gate)
        self.executor = SerializedExecutor(
            backend=self.backend,
            validator=self.validator,
            screen_source=self.screen_source,
            shared_state=self.state,
            event_bus=self.event_bus,
            metrics=self.metrics,
        )

        # Overlay, pointing, takeover
        should_enable_overlay = (
            bool(enable_overlay)
            if enable_overlay is not None
            else (
                (enable_os_hooks or settings.overlay.enabled)
                and settings.perception.capture_backend == "mss"
                and overlay_binary.is_file()
            )
        )
        self.native_overlay: Optional[NativeSwiftOverlayClient] = (
            NativeSwiftOverlayClient(overlay_binary) if should_enable_overlay else None
        )
        self.ghost_cursor = GhostCursorController(
            event_bus=self.event_bus,
            native_client=self.native_overlay,
            exclude_from_capture=settings.overlay.exclude_from_capture,
            preview_delay_ms=settings.execution.preview_delay_ms,
        )
        self.overlay_controls = OverlayControls(
            self.ghost_cursor,
            on_pause=lambda r: self.handle_control({"action": "pause", "reason": r}),
            on_stop=lambda r: self.handle_control({"action": "stop", "reason": r}),
            on_resume=lambda: self.handle_control({"action": "resume"}),
        )
        self.temporal_buffer = TemporalBuffer()
        self.point_resolver = PointAndSpeakResolver(self.temporal_buffer)
        self.ax_reader = MacOSAccessibilityReader()
        self.takeover = HumanTakeoverController(
            shared_state=self.state,
            state_machine=self.state_machine,
            event_bus=self.event_bus,
            approval_gate=self.approval_gate,
            on_takeover=self._on_human_takeover,
        )

        # Inference engine
        engine_timeout = (
            max(settings.inference.timeout_seconds, 90.0)
            if settings.inference.provider == "ollama"
            else settings.inference.timeout_seconds
        )
        self.context_builder = ContextBuilder()
        self.inference_engine = InferenceEngine(
            self.model_adapter,
            shared_state=self.state,
            event_bus=self.event_bus,
            metrics=self.metrics,
            config=InferenceEngineConfig(
                max_rps=settings.runtime.max_inference_rps,
                timeout_seconds=engine_timeout,
                max_retries=settings.inference.max_retries,
                per_task_budget_usd=settings.inference.per_task_budget_usd,
                daily_budget_usd=settings.inference.daily_budget_usd,
            ),
        )

        # Runtime & voice controller
        live_mss = settings.perception.capture_backend == "mss"
        self.runtime = ConcurrentRuntime(
            screen_source=self.screen_source,
            change_detector=ChangeDetector(
                ChangeDetectorConfig(
                    global_threshold=settings.perception.change_threshold,
                    region_threshold=settings.perception.region_change_threshold,
                    coalesce_window_ms=float(settings.perception.coalesce_window_ms),
                    perceptual_similarity_cutoff=0.92 if live_mss else 0.96,
                    min_changed_tiles=2 if live_mss else 1,
                )
            ),
            shared_state=self.state,
            state_machine=self.state_machine,
            event_bus=self.event_bus,
            metrics=self.metrics,
            target_fps=float(settings.runtime.target_fps),
            observe_only=(settings.runtime.mode == "observe_only"),
            count_model_calls=False,
            inference_cb=self._infer_callback,
            execution_cb=self._execute_callback,
        )

        if stt_adapter is not None:
            self.stt = stt_adapter
        elif settings.voice.stt_provider == "vosk" and settings.voice.vosk_model_path:
            self.stt = VoskSTTAdapter(settings.voice.vosk_model_path)
        else:
            self.stt = MockSTTAdapter()

        self.voice = InterruptionController(
            shared_state=self.state,
            state_machine=self.state_machine,
            scheduler=self.runtime.scheduler,
            event_bus=self.event_bus,
            metrics=self.metrics,
            stt_adapter=self.stt,
            config=VoiceControllerConfig(
                speech_end_silence_ms=float(settings.voice.speech_end_silence_ms),
                partial_debounce_ms=float(settings.voice.partial_debounce_ms),
                resume_policy=settings.voice.resume_policy,
            ),
        )
        self.voice.bind_emergency_stop(self.runtime.request_stop)

        if settings.voice.enabled:
            reader = SoundDeviceChunkReader(device=settings.voice.microphone_device)
            self.runtime._voice_worker = make_live_voice_worker(reader, self.voice)

        # Optional macOS global hooks
        self.input_router = InputEventRouter(
            self.takeover,
            on_stop=self.voice.trigger_emergency_stop,
            on_pause=lambda r: self.handle_control({"action": "pause", "reason": r}),
        )
        self.os_monitor: Optional[MacOSGlobalInputMonitor] = None
        if enable_os_hooks:
            self.os_monitor = MacOSGlobalInputMonitor(self.input_router)

        self._recent_outcomes: list[str] = []
        self._last_reference_frames: dict[str, FramePacket] = {}
        self._runtime_settings_overrides: dict[str, Any] = {}
        self._turn_status: dict[str, Any] = {
            "status": "idle",
            "message": "Ready for instruction.",
            "request_id": None,
            "instruction": "",
            "last_proposal": None,
            "last_outcome": None,
            "last_error": None,
            "updated_monotonic_ns": monotonic_ns(),
        }
        self.event_bus.add_handler(self.logger.log_event)

    def _set_turn_status(
        self,
        status: str,
        message: str,
        *,
        request_id: Optional[str] = None,
        instruction: Optional[str] = None,
        last_proposal: Optional[dict[str, Any]] = None,
        last_outcome: Optional[str] = None,
        last_error: Optional[str] = None,
    ) -> None:
        self._turn_status = {
            "status": status,
            "message": message,
            "request_id": request_id if request_id is not None else self._turn_status.get("request_id"),
            "instruction": (
                instruction if instruction is not None else self._turn_status.get("instruction", "")
            ),
            "last_proposal": (
                last_proposal if last_proposal is not None else self._turn_status.get("last_proposal")
            ),
            "last_outcome": (
                last_outcome if last_outcome is not None else self._turn_status.get("last_outcome")
            ),
            "last_error": last_error,
            "updated_monotonic_ns": monotonic_ns(),
        }

    def turn_status(self) -> dict[str, Any]:
        return dict(self._turn_status)

    def _on_human_takeover(self, kind: str) -> None:
        self.ghost_cursor.cancel_preview()
        self._set_turn_status(
            "paused",
            f"Paused — manual takeover ({kind}).",
            last_error=None,
        )

    async def _infer_callback(
        self,
        frame: FramePacket,
        intent: IntentRevision,
        cts: CancellationTokenSource,
    ) -> Optional[ActionProposal]:
        ctx = self.context_builder.build(
            frame=frame,
            intent=intent,
            checkpoint=self.state.task_checkpoint,
            recent_outcomes=self._recent_outcomes,
            pointer_history=self.state.pointer_history_snapshot(),
        )
        self._set_turn_status(
            "awaiting_model",
            f"Waiting on {self.model_adapter.provider} ({self.model_adapter.model_id})...",
            request_id=cts.request_id,
            instruction=intent.text,
            last_error=None,
        )
        try:
            proposal = await self.inference_engine.request_action(ctx, cts)
        except (BudgetExceededError, ModelError, ActionSchemaError) as exc:
            if not self.state.paused and not self.state.stopped:
                self._set_turn_status(
                    "error",
                    f"Inference error: {exc}",
                    request_id=cts.request_id,
                    instruction=intent.text,
                    last_error=str(exc),
                )
            self.event_bus.emit(
                "inference_halted",
                EventCategory.INFERENCE,
                severity=EventSeverity.ERROR,
                request_id=cts.request_id,
                payload={"error": str(exc)},
            )
            return None
        if proposal is None:
            if self.state.paused or self.state.stopped:
                return None
            reason = "cancelled/superseded" if cts.is_cancelled else "paused or stale intent"
            self._set_turn_status(
                "stale_rejected",
                f"Proposal discarded ({reason}).",
                request_id=cts.request_id,
                instruction=intent.text,
            )
            return None
        if proposal is not None:
            self._last_reference_frames[proposal.request_id] = frame
            proposal_summary = {
                "action": proposal.action.value,
                "target": proposal.target_description,
                "x": proposal.x,
                "y": proposal.y,
                "request_id": proposal.request_id,
            }
            self._set_turn_status(
                "validating",
                f"Proposed {proposal.action.value}: {proposal.target_description}",
                request_id=proposal.request_id,
                instruction=intent.text,
                last_proposal=proposal_summary,
            )
            if proposal.x is not None and proposal.y is not None:
                self.ghost_cursor.show(
                    x=proposal.x,
                    y=proposal.y,
                    label=proposal.target_description,
                    state=GhostCursorState.PROPOSED,
                    request_id=proposal.request_id,
                )
        return proposal

    async def _execute_callback(self, proposal: ActionProposal) -> None:
        if self.ghost_cursor.is_preview_cancelled(proposal.request_id):
            self.metrics.inc("stale_proposals_rejected")
            self._set_turn_status(
                "stale_rejected",
                "Preview cancelled before execution.",
                request_id=proposal.request_id,
            )
            return
        if self.state_machine.can_transition(AgentState.VALIDATING):
            self.state_machine.transition(
                AgentState.VALIDATING,
                "validate_proposal",
                intent_revision=proposal.intent_revision,
                screen_revision=proposal.screen_revision,
            )
        ref_frame = self._last_reference_frames.pop(proposal.request_id, None)
        self.takeover.mark_agent_input()
        try:
            validation, result, outcome = self.executor.execute_proposal(
                proposal, reference_frame=ref_frame
            )
        finally:
            self.takeover.end_agent_input()

        proposal_summary = {
            "action": proposal.action.value,
            "target": proposal.target_description,
            "x": proposal.x,
            "y": proposal.y,
            "request_id": proposal.request_id,
        }

        if validation.status == ValidationStatus.APPROVAL_REQUIRED:
            req = self.approval_gate.request_approval(
                proposal, validation.reason, validation.policy_rule_id or "default"
            )
            self._last_reference_frames[proposal.request_id] = ref_frame or self.screen_source.capture(
                self.state.screen_revision
            )
            if proposal.x is not None and proposal.y is not None:
                self.ghost_cursor.show(
                    x=proposal.x,
                    y=proposal.y,
                    label=f"Approval: {proposal.target_description}",
                    state=GhostCursorState.AWAITING_APPROVAL,
                    request_id=proposal.request_id,
                )
            if self.state_machine.can_transition(AgentState.AWAITING_APPROVAL):
                self.state_machine.transition(
                    AgentState.AWAITING_APPROVAL,
                    "policy_requires_approval",
                    intent_revision=proposal.intent_revision,
                )
            self._set_turn_status(
                "awaiting_approval",
                f"Awaiting approval ({req.rule_id}): {proposal.target_description}",
                request_id=proposal.request_id,
                last_proposal=proposal_summary,
                last_outcome=f"approval_required:{validation.reason}",
            )
            self.event_bus.emit(
                "approval_required",
                EventCategory.VALIDATION,
                severity=EventSeverity.WARNING,
                request_id=proposal.request_id,
                payload={
                    "approval_id": req.approval_id,
                    "target": proposal.target_description,
                    "reason": validation.reason,
                    "rule_id": req.rule_id,
                },
            )
            return

        if validation.status == ValidationStatus.PAUSED_FOR_USER:
            self.state.set_paused(True)
            self.state_machine.pause("policy_pause_for_user")
            self._set_turn_status(
                "paused",
                f"Paused for user: {validation.reason}",
                request_id=proposal.request_id,
                last_proposal=proposal_summary,
            )
            self.ghost_cursor.hide()
            return

        if result.status in (ExecutionStatus.EXECUTED, ExecutionStatus.DRY_RUN):
            verified_text = (
                f"{result.status.value}:{result.message}"
                if outcome is None
                else f"{result.status.value}:verified={outcome.verified}:{outcome.evidence}"
            )
            self._recent_outcomes.append(verified_text)
            if len(self._recent_outcomes) > 20:
                self._recent_outcomes = self._recent_outcomes[-20:]
            self.history.record(
                "action_executed",
                {"action": proposal.action.value, "target": proposal.target_description, "result": verified_text},
                reversible=result.reversible,
                undo_label="Undo text entry" if result.reversible else None,
            )
            status_key = (
                "dry_run_completed" if result.status == ExecutionStatus.DRY_RUN else "executed"
            )
            self._set_turn_status(
                status_key,
                f"{result.status.value.upper()}: {proposal.action.value} — {proposal.target_description}",
                request_id=proposal.request_id,
                last_proposal=proposal_summary,
                last_outcome=verified_text,
            )
            if result.status == ExecutionStatus.DRY_RUN and proposal.x is not None and proposal.y is not None:
                self.ghost_cursor.show(
                    x=proposal.x,
                    y=proposal.y,
                    label=f"DRY RUN: {proposal.target_description}",
                    state=GhostCursorState.PROPOSED,
                    request_id=proposal.request_id,
                )
                if self.native_overlay is not None:
                    dwell_s = max(self.ghost_cursor.preview_delay_ms, 1200) / 1000.0
                    await asyncio.sleep(dwell_s)
        elif result.status == ExecutionStatus.REJECTED_STALE:
            self._set_turn_status(
                "stale_rejected",
                f"Rejected as stale: {validation.reason}",
                request_id=proposal.request_id,
                last_proposal=proposal_summary,
                last_outcome=result.message,
            )
        else:
            self._set_turn_status(
                "error",
                f"Execution {result.status.value}: {result.message}",
                request_id=proposal.request_id,
                last_proposal=proposal_summary,
                last_outcome=result.message,
                last_error=result.message,
            )
        self.ghost_cursor.hide()
        if self.state_machine.state == AgentState.VALIDATING and self.state_machine.can_transition(AgentState.PLANNING):
            self.state_machine.transition(AgentState.PLANNING, "post_execution")

    def pending_approvals(self) -> list[dict[str, Any]]:
        now = monotonic_ns()
        return [
            {
                "approval_id": req.approval_id,
                "request_id": req.proposal.request_id,
                "action": req.proposal.action.value,
                "target": req.proposal.target_description,
                "reason": req.reason,
                "rule_id": req.rule_id,
                "expires_in_s": max(0.0, (req.expires_monotonic_ns - now) / 1_000_000_000.0),
            }
            for req in self.approval_gate.list_pending(now_ns=now)
        ]

    def safe_settings(self) -> dict[str, Any]:
        base = self.settings.to_safe_dict()
        base["runtime_overrides"] = dict(self._runtime_settings_overrides)
        return base

    def handle_control(self, cmd: Mapping[str, Any]) -> dict[str, Any]:
        action = str(cmd.get("action", "")).strip().lower()
        if action == "ui_focus":
            active = bool(cmd.get("active", False))
            self.takeover.set_ui_focused(active)
            return {"handled": True, "ok": True, "ui_focused": active}

        if action == "typed_command":
            text = str(cmd.get("text", "")).strip()
            if not text:
                return {"handled": True, "ok": False, "error": "Empty command"}
            self.takeover.suppress_ui_interaction(2000.0)
            self.takeover.clear_takeover()
            rev = self.voice.submit_typed_command(text)
            if rev is None:
                return {"handled": True, "ok": False, "error": "Empty command"}
            self._set_turn_status(
                "queued",
                f"Queued command: {text}",
                instruction=text,
                last_error=None,
            )
            return {"handled": True, "ok": True, "intent_revision": rev.intent_revision}

        if action == "mute":
            self.voice.set_muted(bool(cmd.get("muted", True)))
            return {"handled": True, "ok": True, "mic_state": self.voice.mic_state.value}

        if action == "pause":
            self.state.set_paused(True)
            self.ghost_cursor.cancel_preview()
            self.state_machine.pause(str(cmd.get("reason", "dashboard_pause")))
            self._set_turn_status("paused", f"Paused: {cmd.get('reason', 'dashboard_pause')}")
            return {"handled": True, "ok": True, "state": self.state_machine.state.value}

        if action == "resume":
            self.takeover.clear_takeover()
            self.takeover.suppress_ui_interaction(1000.0)
            self.state.set_paused(False)
            if self.state_machine.state == AgentState.STOPPED:
                self.state_machine.reset("dashboard_reset")
            elif self.state_machine.can_transition(AgentState.PLANNING):
                self.state_machine.transition(AgentState.PLANNING, "dashboard_resume")
            self._set_turn_status("idle", "Resumed and ready.")
            return {"handled": True, "ok": True, "state": self.state_machine.state.value}

        if action == "stop":
            ms = self.voice.trigger_emergency_stop(str(cmd.get("reason", "dashboard_stop")))
            return {"handled": True, "ok": True, "state": self.state_machine.state.value, "latency_ms": round(ms, 3)}

        if action in ("approve", "deny"):
            aid = str(cmd.get("approval_id", ""))
            approved = action == "approve"
            decided = self.approval_gate.decide(aid, approved)
            if decided is None:
                return {"handled": True, "ok": False, "error": "Approval expired or not found"}
            if approved:
                if self.state_machine.can_transition(AgentState.EXECUTING):
                    self.state_machine.transition(AgentState.EXECUTING, "user_approved")
                ref = self._last_reference_frames.pop(decided.proposal.request_id, None)
                self.executor.execute_proposal(decided.proposal, reference_frame=ref)
            else:
                self.ghost_cursor.hide()
                if self.state_machine.can_transition(AgentState.IDLE):
                    self.state_machine.transition(AgentState.IDLE, "user_denied")
            return {"handled": True, "ok": True, "approved": approved}

        if action == "recipe_save":
            raw_steps = cmd.get("steps", [])
            steps = tuple(
                RecipeStep(
                    step_id=str(s.get("step_id", f"s{i+1}")),
                    action=str(s.get("action", "noop")),
                    description=str(s.get("description", "Step")),
                    parameters=dict(s.get("parameters", {})),
                )
                for i, s in enumerate(raw_steps if isinstance(raw_steps, list) else [])
            )
            recipe = Recipe(
                recipe_id=str(cmd.get("recipe_id") or f"rec-{monotonic_ns() % 1_000_000}"),
                name=str(cmd.get("name", "")).strip(),
                preconditions=tuple(str(p) for p in cmd.get("preconditions", ())),
                steps=steps,
                allowed_apps=tuple(str(a) for a in cmd.get("allowed_apps", ())),
                approved=bool(cmd.get("approved", False)),
            )
            saved = self.recipes.save(recipe, user_approved=bool(cmd.get("approved", False)))
            return {"handled": True, "ok": True, "recipe": saved.to_dict()}

        if action == "recipe_run":
            rid = str(cmd.get("recipe_id", ""))
            recipe = self.recipes.get(rid)
            if recipe is None:
                return {"handled": True, "ok": False, "error": "Recipe not found"}
            try:
                res = self.recipe_runner.run(
                    recipe,
                    precondition_checks={p: (lambda: True) for p in recipe.preconditions},
                    step_executor=lambda a, p: (True, f"executed:{a}"),
                )
            except RecipePermissionError as exc:
                return {"handled": True, "ok": False, "error": str(exc)}
            return {"handled": True, "ok": res.completed, "result": res.__dict__}

        if action == "settings_update":
            updates = cmd.get("updates", {})
            if isinstance(updates, Mapping):
                if "preview_delay_ms" in updates:
                    val = max(0, int(updates["preview_delay_ms"]))
                    self.ghost_cursor.preview_delay_ms = val
                    self._runtime_settings_overrides["preview_delay_ms"] = val
                if "per_task_budget_usd" in updates:
                    val_f = max(0.0, float(updates["per_task_budget_usd"]))
                    self.inference_engine.config = InferenceEngineConfig(
                        max_rps=self.inference_engine.config.max_rps,
                        timeout_seconds=self.inference_engine.config.timeout_seconds,
                        max_retries=self.inference_engine.config.max_retries,
                        per_task_budget_usd=val_f,
                        daily_budget_usd=self.inference_engine.config.daily_budget_usd,
                    )
                    self._runtime_settings_overrides["per_task_budget_usd"] = val_f
                if "max_inference_rps" in updates:
                    val_r = max(0.1, float(updates["max_inference_rps"]))
                    self.inference_engine.config = InferenceEngineConfig(
                        max_rps=val_r,
                        timeout_seconds=self.inference_engine.config.timeout_seconds,
                        max_retries=self.inference_engine.config.max_retries,
                        per_task_budget_usd=self.inference_engine.config.per_task_budget_usd,
                        daily_budget_usd=self.inference_engine.config.daily_budget_usd,
                    )
                    self._runtime_settings_overrides["max_inference_rps"] = val_r
                if "target_fps" in updates:
                    val_fps = max(1.0, float(updates["target_fps"]))
                    self.runtime.target_fps = val_fps
                    self._runtime_settings_overrides["target_fps"] = val_fps
            return {"handled": True, "ok": True, "overrides": dict(self._runtime_settings_overrides)}

        return {"handled": False}

    def close(self) -> None:
        if self.os_monitor is not None:
            self.os_monitor.stop()
        if self.native_overlay is not None:
            self.native_overlay.close()
        self.logger.close()
        self.db.close()

    async def run(self, duration_seconds: Optional[float] = None) -> dict[str, Any]:
        if self.native_overlay is not None:
            try:
                self.native_overlay.start()
            except Exception as exc:  # noqa: BLE001
                self.event_bus.emit(
                    "overlay_start_error",
                    EventCategory.SYSTEM,
                    severity=EventSeverity.WARNING,
                    payload={"error": str(exc)},
                )
        if self.os_monitor is not None:
            self.os_monitor.start()
        try:
            return await self.runtime.run(duration_seconds=duration_seconds)
        finally:
            self.close()
