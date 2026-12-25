"""Thin CLI entry point for Project Reflex (status, validate-config, observe, serve, demo)."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional, Sequence

from reflex import __version__
from reflex.config import load_action_policy, load_dotenv, load_settings
from reflex.contracts.actions import ActionProposal, ActionType
from reflex.contracts.frames import Region
from reflex.contracts.intent import PointerSample, TranscriptKind, TranscriptSegment
from reflex.contracts.tasks import Recipe, RecipeStep, TaskCheckpoint, TaskStatus, TaskStep
from reflex.execution import FixtureDesktopBackend
from reflex.perception.change_detector import ChangeDetector, ChangeDetectorConfig
from reflex.perception.pointer_tracker import UIElementCandidate
from reflex.perception.screen_capture import FakeScreenSource, MSSScreenSource, ScreenSource
from reflex.runtime import AgentState, ConcurrentRuntime
from reflex.runtime.session import ReflexSession
from reflex.telemetry import JsonlEventLogger, ReflexLocalServer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reflex",
        description="Project Reflex — real-time concurrent computer-use AI runtime",
    )
    parser.add_argument("--config", default="config/settings.yaml", help="Path to settings YAML")
    parser.add_argument(
        "--policy", default="config/action_policy.yaml", help="Path to action policy YAML"
    )
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="Validate and print safe runtime configuration summary")
    sub.add_parser("validate-config", help="Validate settings and action policy files")
    obs = sub.add_parser(
        "observe",
        help="Run concurrent runtime in observation-only mode (no desktop actions)",
    )
    obs.add_argument("--duration", type=float, default=1.0, help="Observation duration in seconds")
    obs.add_argument("--fps", type=float, default=None, help="Override target capture FPS")
    obs.add_argument(
        "--backend", choices=("fake", "mss"), default=None, help="Screen capture backend"
    )
    srv = sub.add_parser(
        "serve",
        help="Launch fully wired ReflexSession + secured loopback dashboard server",
    )
    srv.add_argument("--port", type=int, default=None, help="Override loopback port")
    srv.add_argument("--host", default=None, help="Loopback host (127.0.0.1/localhost/::1)")
    srv.add_argument(
        "--provider",
        choices=("mock", "gemini", "anthropic", "ollama"),
        default=None,
        help="Override inference provider (gemini, ollama, anthropic, or mock)",
    )
    srv.add_argument(
        "--model",
        default=None,
        help="Override model ID (e.g. gemini-2.5-flash)",
    )
    srv.add_argument(
        "--backend",
        choices=("fake", "mss"),
        default=None,
        help="Screen capture backend (mss for live macOS capture)",
    )
    srv.add_argument(
        "--enable-voice",
        action="store_true",
        help="Enable live microphone capture with Vosk/mock STT",
    )
    srv.add_argument(
        "--vosk-model",
        default=None,
        help="Path to local Vosk model directory (selects stt_provider=vosk)",
    )
    srv.add_argument(
        "--enable-os-hooks",
        action="store_true",
        help="Attempt macOS Accessibility / global hotkey hooks (requires Accessibility grant)",
    )
    sub.add_parser(
        "demo",
        help="Run the scripted safe fixture demo (correction, point-and-speak, takeover, recipe)",
    )
    return parser


def _run_demo(config_path: str, policy_path: str) -> dict[str, object]:
    settings = load_settings(config_path)
    with tempfile.TemporaryDirectory() as tmpdir:
        source = FakeScreenSource(width=320, height=180)
        fixture = FixtureDesktopBackend(source)
        fixture.add_widget("backend_folder", "backend", Region(120, 60, 70, 50))
        session = ReflexSession(
            settings,
            policy_path=policy_path,
            screen_source=source,
            backend=fixture,
            db_path=Path(tmpdir) / "demo.sqlite3",
            recordings_dir=Path(tmpdir) / "recordings",
        )
        try:
            # 1. Mid-sentence correction
            r1 = session.voice.submit_typed_command("Open YouTube")
            r2 = session.voice.submit_typed_command("Actually open Spotify")

            # 2. Point-and-speak resolution
            session.temporal_buffer.record_snapshot(
                1000,
                1,
                [UIElementCandidate("f2", "backend", "folder", Region(120, 60, 70, 50))],
            )
            session.temporal_buffer.record_pointer(PointerSample(140, 80, 1000, 1))
            session.temporal_buffer.record_pointer(PointerSample(20, 20, 2000, 1))
            resolved = session.point_resolver.resolve(
                TranscriptSegment("u1", TranscriptKind.FINAL, "open this folder", 1100, 1800)
            )

            # 3. 5-file rename + manual takeover + resume
            cp = TaskCheckpoint(
                "demo-rename",
                "Rename five files",
                r2.intent_revision if r2 else 1,
                TaskStatus.ACTIVE,
                tuple(TaskStep(f"s{i}", f"Rename file {i}") for i in range(1, 6)),
                1000,
            )
            session.checkpoints.save(cp)
            for i in range(1, 4):
                cp = session.checkpoints.mark_step_verified(cp, f"s{i}", evidence=f"final_{i}.txt")
            took_over = session.takeover.observe_input_event("mouse_click", origin_is_agent=False)
            resumed = session.takeover.resume_after_reobserve(lambda: source.capture(session.state.screen_revision))
            for i in (4, 5):
                cp = session.checkpoints.mark_step_verified(cp, f"s{i}", evidence=f"final_{i}.txt")

            # 4. Approved local recipe (0 model calls)
            rec = session.recipes.save(
                Recipe(
                    "demo-rec",
                    "rename_batch",
                    ("folder_exists",),
                    (RecipeStep("rs1", "rename", "Rename batch", {}),),
                    approved=True,
                ),
                user_approved=True,
            )
            rec_res = session.recipe_runner.run(
                rec,
                precondition_checks={"folder_exists": lambda: True},
                step_executor=lambda a, p: (True, "ok"),
            )

            # 5. Approval gate check for consequential action
            del_prop = ActionProposal(
                "demo-del", ActionType.CLICK, session.state.screen_revision, session.state.intent_revision, "Delete temp.txt", x=10, y=10
            )
            val = session.validator.validate(
                del_prop,
                current_intent_revision=session.state.intent_revision,
                paused=False,
                stopped=False,
                current_frame=source.capture(session.state.screen_revision),
            )

            return {
                "mode": "safe_fixture_demo",
                "mid_sentence_correction": {
                    "first_rev": r1.intent_revision if r1 else None,
                    "final_rev": r2.intent_revision if r2 else None,
                    "final_text": r2.text if r2 else None,
                },
                "point_and_speak": {
                    "resolved_id": resolved.resolved.element_id if resolved.resolved else None,
                    "needs_clarification": resolved.needs_clarification,
                },
                "takeover_and_checkpoint": {
                    "took_over": took_over,
                    "resumed_after_reobserve": resumed,
                    "final_status": cp.status.value,
                    "completed_steps": len(cp.completed_steps),
                },
                "recipe": {
                    "completed": rec_res.completed,
                    "model_calls": rec_res.model_calls,
                },
                "safety_gate": {
                    "delete_validation_status": val.status.value,
                    "policy_rule_id": val.policy_rule_id,
                },
            }
        finally:
            session.close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    command = args.command or "status"
    load_dotenv()

    try:
        settings = load_settings(args.config)
        policy = load_action_policy(args.policy)
    except Exception as exc:  # noqa: BLE001
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    if command == "validate-config":
        print(
            f"OK: settings valid (mode={settings.runtime.mode}, "
            f"dry_run={settings.execution.dry_run}); "
            f"policy v{policy.version} ({len(policy.rules)} rules)"
        )
        return 0

    if command == "demo":
        print(json.dumps(_run_demo(args.config, args.policy), indent=2))
        return 0

    if command == "observe":
        backend = args.backend or settings.perception.capture_backend
        fps = args.fps or float(settings.runtime.target_fps)
        source: ScreenSource
        if backend == "mss":
            source = MSSScreenSource(monitor_index=settings.perception.selected_display_index + 1)
        else:
            source = FakeScreenSource()
        detector = ChangeDetector(
            ChangeDetectorConfig(
                global_threshold=settings.perception.change_threshold,
                region_threshold=settings.perception.region_change_threshold,
                coalesce_window_ms=float(settings.perception.coalesce_window_ms),
            )
        )
        runtime = ConcurrentRuntime(
            screen_source=source,
            change_detector=detector,
            target_fps=fps,
            observe_only=True,
        )
        logger = JsonlEventLogger(
            settings.persistence.telemetry_jsonl_path,
            enabled=True,
            redact=settings.persistence.redact_sensitive_fields,
        )
        runtime.event_bus.add_handler(logger.log_event)
        try:
            report = asyncio.run(runtime.run(duration_seconds=max(0.05, args.duration)))
        finally:
            logger.close()
        print(json.dumps(report, indent=2))
        return 0

    if command == "serve":
        from dataclasses import replace

        host = args.host or settings.server.host
        port = args.port if args.port is not None else settings.server.port
        token = os.environ.get("REFLEX_WS_TOKEN") or None
        if args.provider or args.model:
            provider = args.provider or settings.inference.provider
            model_id = args.model or (
                "gemini-2.5-flash"
                if provider == "gemini"
                else "qwen3-vl:8b-instruct"
                if provider == "ollama"
                else settings.inference.model_id
            )
            settings = replace(
                settings,
                inference=replace(settings.inference, provider=provider, model_id=model_id),
            )
        if args.backend:
            settings = replace(
                settings,
                perception=replace(settings.perception, capture_backend=args.backend),
            )
        if args.enable_voice or args.vosk_model:
            vosk_path = args.vosk_model or settings.voice.vosk_model_path
            stt_provider = "vosk" if vosk_path else settings.voice.stt_provider
            settings = replace(
                settings,
                voice=replace(
                    settings.voice,
                    enabled=True,
                    stt_provider=stt_provider,
                    vosk_model_path=vosk_path,
                ),
            )
        session = ReflexSession(
            settings,
            policy_path=args.policy,
            enable_os_hooks=bool(args.enable_os_hooks),
        )
        static_dir = Path("dashboard/dist")
        server = ReflexLocalServer(
            shared_state=session.state,
            state_machine=session.state_machine,
            event_bus=session.event_bus,
            metrics=session.metrics,
            host=host,
            port=port,
            auth_token=token,
            allowed_origins=settings.server.allowed_origins,
            static_dir=static_dir if static_dir.is_dir() else None,
            replay_recorder=session.replay,
            recipe_manager=session.recipes,
            checkpoint_manager=session.checkpoints,
            approvals_provider=session.pending_approvals,
            on_command=session.handle_control,
            settings_provider=session.safe_settings,
            turn_status_provider=session.turn_status,
        )

        async def _serve_forever() -> None:
            bound = await server.start()
            overlay_state = "enabled" if session.native_overlay is not None else "disabled"
            print(
                f"Reflex fully wired session running (mode={settings.runtime.mode}, "
                f"dry_run={settings.execution.dry_run}, overlay={overlay_state}):\n"
                f"  Dashboard URL: http://{host}:{bound}/?token={server.auth_token}\n"
                f"  WebSocket URL: ws://{host}:{bound}/ws?token={server.auth_token}\n"
                f"  Session token: {server.auth_token}",
                flush=True,
            )
            try:
                await session.run()
            finally:
                await server.close()

        try:
            asyncio.run(_serve_forever())
        except KeyboardInterrupt:
            pass
        return 0

    summary = {
        "name": "Project Reflex",
        "version": __version__,
        "initial_state": AgentState.IDLE.value,
        "mode": settings.runtime.mode,
        "dry_run": settings.execution.dry_run,
        "target_fps": settings.runtime.target_fps,
        "latest_frame_capacity": settings.runtime.latest_frame_capacity,
        "capture_backend": settings.perception.capture_backend,
        "stt_provider": settings.voice.stt_provider,
        "model_provider": settings.inference.provider,
        "policy_version": policy.version,
        "policy_rules_count": len(policy.rules),
        "raw_media_recording": (
            settings.persistence.record_raw_screenshots
            or settings.persistence.record_raw_audio
        ),
        "ws_bind": f"{settings.server.host}:{settings.server.port}",
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
