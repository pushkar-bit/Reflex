"""Phase 8 tests: loopback WebSocket/HTTP auth, origin check, controls, and opt-in replay."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path

from reflex.contracts import EventCategory
from reflex.runtime import AgentState, EventBus, SharedRuntimeState, StateMachine
from reflex.telemetry import MetricsCollector, ReflexLocalServer, ReplayRecorder


class TestLocalServerAndReplay(unittest.TestCase):
    def test_loopback_only_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ReflexLocalServer(
                shared_state=SharedRuntimeState(),
                state_machine=StateMachine(),
                event_bus=EventBus(),
                metrics=MetricsCollector(),
                host="0.0.0.0",
            )

    def test_replay_opt_in_strips_raw_media_and_deletes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bus = EventBus(simulated=True)
            rec = ReplayRecorder(tmpdir, enabled=False, record_raw_media=False)
            evt = bus.emit(
                "frame_debug",
                EventCategory.PERCEPTION,
                payload={"fps": 30, "api_key": "sk-secret", "raw_image": "huge-base64"},
            )
            self.assertFalse(rec.record(evt))  # disabled by default
            sid = rec.start("sess-1")
            self.assertTrue(rec.record(evt))
            rec.stop()

            loaded = rec.load_recording(sid)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["payload"]["api_key"], "[REDACTED]")
            self.assertNotIn("raw_image", loaded[0]["payload"])
            self.assertTrue(rec.delete_recording(sid))
            self.assertEqual(rec.list_recordings(), [])

    def test_http_auth_origin_and_websocket_control(self) -> None:
        async def scenario() -> None:
            state = SharedRuntimeState()
            sm = StateMachine()
            bus = EventBus(simulated=True)
            metrics = MetricsCollector(simulated=True)
            srv = ReflexLocalServer(
                shared_state=state,
                state_machine=sm,
                event_bus=bus,
                metrics=metrics,
                host="127.0.0.1",
                port=0,
                auth_token="test-token-123",
                allowed_origins=("http://localhost:5173",),
            )
            port = await srv.start()
            try:
                # 1. Missing token -> 401
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                await w.drain()
                head = (await r.read()).decode("utf-8")
                self.assertIn("401 Unauthorized", head)
                w.close()

                # 2. Disallowed origin -> 403
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(
                    b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Origin: https://evil.example\r\n"
                    b"Authorization: Bearer test-token-123\r\n\r\n"
                )
                await w.drain()
                head = (await r.read()).decode("utf-8")
                self.assertIn("403 Forbidden", head)
                w.close()

                # 3. Valid token -> 200 snapshot
                r, w = await asyncio.open_connection("127.0.0.1", port)
                w.write(
                    b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Origin: http://localhost:5173\r\n"
                    b"Authorization: Bearer test-token-123\r\n\r\n"
                )
                await w.drain()
                resp = (await r.read()).decode("utf-8")
                self.assertIn("200 OK", resp)
                body = json.loads(resp.split("\r\n\r\n", 1)[1])
                self.assertEqual(body["state"], "IDLE")
                w.close()

                # 4. WebSocket upgrade + pause command
                r, w = await asyncio.open_connection("127.0.0.1", port)
                ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
                w.write(
                    f"GET /ws?token=test-token-123 HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{port}\r\n"
                    f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {ws_key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
                )
                await w.drain()
                hs = (await r.readuntil(b"\r\n\r\n")).decode("iso-8859-1")
                self.assertIn("101 Switching Protocols", hs)

                # Read initial snapshot frame (unmasked server frame)
                hdr = await r.readexactly(2)
                length = hdr[1] & 0x7F
                if length == 126:
                    length = int.from_bytes(await r.readexactly(2), "big")
                snap = json.loads((await r.readexactly(length)).decode("utf-8"))
                self.assertEqual(snap["type"], "snapshot")

                # Execute pause via HTTP control endpoint
                cr, cw = await asyncio.open_connection("127.0.0.1", port)
                payload = json.dumps({"action": "pause"}).encode("utf-8")
                cw.write(
                    b"POST /api/control HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Authorization: Bearer test-token-123\r\n"
                    + f"Content-Length: {len(payload)}\r\n\r\n".encode()
                    + payload
                )
                await cw.drain()
                cresp = (await cr.read()).decode("utf-8")
                self.assertIn("200 OK", cresp)
                self.assertEqual(sm.state, AgentState.PAUSED)
                cw.close()
                w.close()
            finally:
                await srv.close()

        asyncio.run(scenario())

    def test_perception_flood_never_evicts_inference_events(self) -> None:
        state = SharedRuntimeState()
        sm = StateMachine()
        bus = EventBus(simulated=True)
        metrics = MetricsCollector(simulated=True)
        srv = ReflexLocalServer(
            shared_state=state,
            state_machine=sm,
            event_bus=bus,
            metrics=metrics,
            host="127.0.0.1",
            port=0,
            auth_token="tok-buf",
        )
        bus.add_handler(srv._handle_runtime_event)
        try:
            bus.emit("action_proposed", EventCategory.INFERENCE, payload={"action": "click"})
            bus.emit("transcript_final", EventCategory.VOICE, payload={"text": "open folder"})
            for i in range(500):
                bus.emit("frame_captured", EventCategory.PERCEPTION, payload={"frame": i})
            snap = srv.build_snapshot()
            cats = {e["category"] for e in snap["recent_events"]}
            self.assertIn("inference", cats)
            self.assertIn("voice", cats)
            self.assertIn("perception", cats)
            self.assertEqual(snap["event_counts_by_category"]["inference"], 1)
            self.assertEqual(snap["event_counts_by_category"]["voice"], 1)
            self.assertEqual(snap["event_counts_by_category"]["perception"], 60)
        finally:
            bus.remove_handler(srv._handle_runtime_event)


if __name__ == "__main__":
    unittest.main()
