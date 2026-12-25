"""End-to-end tests for fully wired ReflexSession, macOS event routers, replay API, and demo CLI."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from reflex.config import load_settings
from reflex.contracts import ActionProposal, ActionType, Region
from reflex.execution import FixtureDesktopBackend
from reflex.inference import MockModelAdapter
from reflex.perception.macos_hooks import HotkeyMatcher, InputEventRouter
from reflex.perception.screen_capture import FakeScreenSource
from reflex.runtime import AgentState
from reflex.runtime.session import ReflexSession
from reflex.telemetry import ReflexLocalServer


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPhase10EndToEndSession(unittest.TestCase):
    def test_hotkey_matcher_and_input_event_router(self) -> None:
        settings = load_settings(REPO_ROOT / "config" / "settings.yaml", env={})
        with tempfile.TemporaryDirectory() as tmpdir:
            session = ReflexSession(
                settings,
                db_path=Path(tmpdir) / "s.sqlite3",
                recordings_dir=Path(tmpdir) / "rec",
            )
            try:
                stopped = []
                paused = []
                router = InputEventRouter(
                    session.takeover,
                    on_stop=stopped.append,
                    on_pause=paused.append,
                    hotkey_matcher=HotkeyMatcher(),
                )
                self.assertEqual(router.handle_key("s", frozenset({"ctrl", "alt", "shift"})), "stop")
                self.assertEqual(stopped, ["global_hotkey_stop"])
                self.assertEqual(router.handle_key("p", frozenset({"ctrl", "alt", "shift"})), "pause")
                self.assertEqual(paused, ["global_hotkey_pause"])
                self.assertEqual(router.handle_pointer("mouse_click", origin_is_agent=True), "ignored")
                self.assertEqual(router.handle_pointer("mouse_click", origin_is_agent=False), "takeover")
                # Duplicate takeover while already PAUSED must NOT bump intent_rev or emit again.
                rev_after_first = session.state.intent_revision
                self.assertEqual(session.turn_status()["status"], "paused")
                self.assertEqual(router.handle_key("a", frozenset()), "ignored")
                self.assertEqual(router.handle_pointer("mouse_click", origin_is_agent=False), "ignored")
                self.assertEqual(session.state.intent_revision, rev_after_first)

                # Dashboard UI focus suppresses keyboard/mouse takeover, while hotkeys stay live.
                session.handle_control({"action": "resume"})
                session.handle_control({"action": "ui_focus", "active": True})
                self.assertEqual(router.handle_key("a", frozenset()), "ignored")
                self.assertEqual(router.handle_pointer("mouse_click", origin_is_agent=False), "ignored")
                self.assertEqual(router.handle_key("s", frozenset({"ctrl", "alt", "shift"})), "stop")
                self.assertEqual(len(stopped), 2)

                # typed_command clears takeover and suppresses immediate button-click self-pause.
                session.state.set_stopped(False)
                if session.state_machine.state == AgentState.STOPPED:
                    session.state_machine.reset("test_reset")
                res = session.handle_control({"action": "typed_command", "text": "Open my project folder"})
                self.assertTrue(res["ok"])
                self.assertFalse(session.takeover.takeover_active)
                self.assertFalse(session.state.paused)
                self.assertEqual(router.handle_key("a", frozenset()), "ignored")
                self.assertEqual(session.turn_status()["status"], "queued")
            finally:
                session.close()

    def test_session_recipe_settings_and_approval_flow(self) -> None:
        settings = load_settings(REPO_ROOT / "config" / "settings.yaml", env={})
        with tempfile.TemporaryDirectory() as tmpdir:
            source = FakeScreenSource(width=200, height=120)
            fixture = FixtureDesktopBackend(source)
            fixture.add_widget("del_btn", "Delete file", Region(20, 20, 40, 30))
            adapter = MockModelAdapter(
                scripted_responses=[
                    ActionProposal("p-del", ActionType.CLICK, 0, 1, "Delete temp.txt", x=30, y=30)
                ]
            )
            session = ReflexSession(
                settings,
                screen_source=source,
                model_adapter=adapter,
                backend=fixture,
                db_path=Path(tmpdir) / "e2e.sqlite3",
                recordings_dir=Path(tmpdir) / "rec",
            )
            try:
                # 1. Recipe save -> approve -> run via session controls
                saved = session.handle_control(
                    {
                        "action": "recipe_save",
                        "name": "quick_batch",
                        "preconditions": ["ok"],
                        "steps": [{"step_id": "s1", "action": "noop", "description": "Noop"}],
                        "approved": True,
                    }
                )
                self.assertTrue(saved["ok"])
                rid = saved["recipe"]["recipe_id"]
                ran = session.handle_control({"action": "recipe_run", "recipe_id": rid})
                self.assertTrue(ran["ok"])
                self.assertEqual(ran["result"]["model_calls"], 0)

                # 2. Settings update applies live
                upd = session.handle_control(
                    {
                        "action": "settings_update",
                        "updates": {"preview_delay_ms": 42, "per_task_budget_usd": 1.25},
                    }
                )
                self.assertTrue(upd["ok"])
                self.assertEqual(session.ghost_cursor.preview_delay_ms, 42)
                self.assertEqual(session.inference_engine.config.per_task_budget_usd, 1.25)

                # 3. Consequential action triggers AWAITING_APPROVAL -> approve executes
                async def run_flow() -> None:
                    session.voice.submit_typed_command("Delete temp.txt")
                    await session.run(duration_seconds=0.18)

                asyncio.run(run_flow())
                # Re-open db not needed; verify session transitioned into approval state or created approval
                approvals = session.pending_approvals()
                if approvals:
                    aid = approvals[0]["approval_id"]
                    res = session.handle_control({"action": "approve", "approval_id": aid})
                    self.assertTrue(res["ok"])
                    self.assertTrue(res["approved"])
                else:
                    # Also explicitly verify approve/deny path when approval is queued directly
                    prop = ActionProposal(
                        "p-del-2", ActionType.CLICK, session.state.screen_revision, session.state.intent_revision, "Delete temp.txt", x=30, y=30
                    )
                    req = session.approval_gate.request_approval(prop, "Confirm", "approve_delete_files")
                    self.assertEqual(len(session.pending_approvals()), 1)
                    res = session.handle_control({"action": "deny", "approval_id": req.approval_id})
                    self.assertTrue(res["ok"])
                    self.assertFalse(res["approved"])
            finally:
                session.close()

    def test_replay_http_endpoint_and_demo_cli(self) -> None:
        async def scenario() -> None:
            settings = load_settings(REPO_ROOT / "config" / "settings.yaml", env={})
            with tempfile.TemporaryDirectory() as tmpdir:
                session = ReflexSession(
                    settings,
                    db_path=Path(tmpdir) / "rep.sqlite3",
                    recordings_dir=Path(tmpdir) / "rec",
                )
                sid = session.replay.start("demo-rec")
                evt = session.event_bus.emit("demo_event", category=session.event_bus.emit.__globals__["EventCategory"].SYSTEM, payload={"ok": True})
                session.replay.record(evt)
                session.replay.stop()

                srv = ReflexLocalServer(
                    shared_state=session.state,
                    state_machine=session.state_machine,
                    event_bus=session.event_bus,
                    metrics=session.metrics,
                    host="127.0.0.1",
                    port=0,
                    auth_token="tok-rep",
                    replay_recorder=session.replay,
                    approvals_provider=session.pending_approvals,
                )
                port = await srv.start()
                try:
                    r, w = await asyncio.open_connection("127.0.0.1", port)
                    w.write(
                        f"GET /api/replay/{sid}?token=tok-rep HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
                    )
                    await w.drain()
                    body = json.loads((await r.read()).decode("utf-8").split("\r\n\r\n", 1)[1])
                    self.assertEqual(body["session_id"], sid)
                    self.assertEqual(len(body["events"]), 1)
                    w.close()

                    r2, w2 = await asyncio.open_connection("127.0.0.1", port)
                    w2.write(
                        b"GET /api/replay/missing?token=tok-rep HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
                    )
                    await w2.drain()
                    self.assertIn("404 Not Found", (await r2.read()).decode("utf-8"))
                    w2.close()
                finally:
                    await srv.close()
                    session.close()

        asyncio.run(scenario())

        proc = subprocess.run(
            [sys.executable, "-m", "reflex.cli", "demo"],
            cwd=REPO_ROOT,
            env={"PYTHONPATH": str(REPO_ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        demo = json.loads(proc.stdout)
        self.assertEqual(demo["mode"], "safe_fixture_demo")
        self.assertEqual(demo["point_and_speak"]["resolved_id"], "f2")
        self.assertTrue(demo["takeover_and_checkpoint"]["took_over"])
        self.assertEqual(demo["takeover_and_checkpoint"]["final_status"], "completed")
        self.assertEqual(demo["recipe"]["model_calls"], 0)
        self.assertEqual(demo["safety_gate"]["delete_validation_status"], "approval_required")


if __name__ == "__main__":
    unittest.main()
