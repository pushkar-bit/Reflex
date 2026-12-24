"""Secured loopback HTTP + RFC 6455 WebSocket API server for the Reflex dashboard (FR-14, SEC-11).

Implemented with pure Python stdlib asyncio so it runs with zero extra packages.
Security guarantees:
- Binds strictly to loopback (127.0.0.1, localhost, ::1).
- Validates Origin header against allowed_origins.
- Requires per-session token (constant-time comparison via hmac.compare_digest).
- Never exposes secrets in responses or WebSocket broadcasts.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import mimetypes
import secrets
import struct
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional, Sequence

from reflex.config import redact_secrets
from reflex.contracts.telemetry import EventCategory, TelemetryEvent
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.runtime.state_machine import AgentState, StateMachine
from reflex.telemetry.metrics import MetricsCollector
from reflex.telemetry.replay import ReplayRecorder

if TYPE_CHECKING:
    from reflex.tasks.checkpoint import CheckpointManager
    from reflex.tasks.recipes import RecipeManager


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_DEFAULT_CATEGORY_BUFFER_CAP = 100
_PERCEPTION_BUFFER_CAP = 60
_PERCEPTION_SNAPSHOT_LIMIT = 30


def _ws_accept_key(client_key: str) -> str:
    digest = hashlib.sha1((client_key.strip() + _WS_MAGIC).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def _encode_ws_text(message: str) -> bytes:
    payload = message.encode("utf-8")
    length = len(payload)
    header = bytearray([0x81])  # FIN + text frame
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


async def _read_ws_frame(reader: asyncio.StreamReader) -> Optional[tuple[int, bytes]]:
    try:
        head = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b1, b2 = head[0], head[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if masked else b""
    data = bytearray(await reader.readexactly(length))
    if masked:
        for i in range(length):
            data[i] ^= mask[i % 4]
    return opcode, bytes(data)


class ReflexLocalServer:
    """Loopback HTTP + WebSocket API server powering the live Reflex dashboard."""

    def __init__(
        self,
        *,
        shared_state: SharedRuntimeState,
        state_machine: StateMachine,
        event_bus: EventBus,
        metrics: MetricsCollector,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: Optional[str] = None,
        allowed_origins: Sequence[str] = (
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://127.0.0.1:8765",
            "http://localhost:8765",
        ),
        static_dir: Optional[Path] = None,
        replay_recorder: Optional[ReplayRecorder] = None,
        recipe_manager: Optional[RecipeManager] = None,
        checkpoint_manager: Optional[CheckpointManager] = None,
        approvals_provider: Optional[Callable[[], list[dict[str, Any]]]] = None,
        on_command: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        settings_provider: Optional[Callable[[], Mapping[str, Any]]] = None,
        turn_status_provider: Optional[Callable[[], Mapping[str, Any]]] = None,
    ) -> None:
        if host not in _LOOPBACK_HOSTS:
            raise ValueError(f"ReflexLocalServer must bind to loopback only, got {host!r}")
        self.host = host
        self.port = port
        self.auth_token = auth_token or secrets.token_urlsafe(24)
        self.allowed_origins = frozenset(allowed_origins)
        self.state = shared_state
        self.state_machine = state_machine
        self.event_bus = event_bus
        self.metrics = metrics
        self.static_dir = static_dir
        self.replay = replay_recorder or ReplayRecorder(enabled=False)
        self.recipe_manager = recipe_manager
        self.checkpoint_manager = checkpoint_manager
        self._approvals_provider = approvals_provider
        self._on_command = on_command
        self._settings_provider = settings_provider
        self._turn_status_provider = turn_status_provider
        self._server: Optional[asyncio.AbstractServer] = None
        self._ws_clients: set[asyncio.StreamWriter] = set()
        self._events_by_category: dict[str, list[dict[str, Any]]] = {}
        self._bound_port: int = port
        self._event_bus_handler = self._handle_runtime_event
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    @property
    def bound_port(self) -> int:
        return self._bound_port

    def _origin_allowed(self, origin: Optional[str]) -> bool:
        if not origin:
            # Non-browser local CLI clients don't send Origin.
            return True
        if origin in self.allowed_origins:
            return True
        # Also allow dynamically bound loopback port for built static dashboard.
        if origin in (f"http://127.0.0.1:{self._bound_port}", f"http://localhost:{self._bound_port}"):
            return True
        return False

    def _token_valid(self, headers: Mapping[str, str], query: Mapping[str, list[str]]) -> bool:
        candidate = ""
        auth_header = headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            candidate = auth_header[7:].strip()
        elif "token" in query and query["token"]:
            candidate = query["token"][0]
        if not candidate:
            return False
        return hmac.compare_digest(candidate, self.auth_token)

    def _collect_recent_events(self) -> list[dict[str, Any]]:
        """Merge protected per-category ring buffers so perception never evicts other events."""
        merged: list[dict[str, Any]] = []
        for cat, items in self._events_by_category.items():
            if cat == EventCategory.PERCEPTION.value:
                merged.extend(items[-_PERCEPTION_SNAPSHOT_LIMIT:])
            else:
                merged.extend(items)
        merged.sort(key=lambda e: int(e.get("monotonic_ns", 0) or 0))
        return merged

    def build_snapshot(self) -> dict[str, Any]:
        intent = self.state.current_intent
        checkpoint = self.state.task_checkpoint
        recipes_list = (
            [r.to_dict() for r in self.recipe_manager.list_all()]
            if self.recipe_manager is not None
            else []
        )
        event_counts = {cat: len(items) for cat, items in self._events_by_category.items()}
        return redact_secrets(
            {
                "type": "snapshot",
                "state": self.state_machine.state.value,
                "paused": self.state.paused,
                "stopped": self.state.stopped,
                "screen_revision": self.state.screen_revision,
                "intent_revision": self.state.intent_revision,
                "active_window_title": self.state.active_window_title,
                "current_instruction": intent.text if intent else "",
                "turn_status": (
                    dict(self._turn_status_provider()) if self._turn_status_provider else None
                ),
                "metrics": self.metrics.snapshot(),
                "checkpoint": checkpoint.to_dict() if checkpoint else None,
                "approvals": self._approvals_provider() if self._approvals_provider else [],
                "recipes": recipes_list,
                "recordings": self.replay.list_recordings(),
                "recording_active": self.replay.active_session_id is not None,
                "recent_events": self._collect_recent_events(),
                "event_counts_by_category": event_counts,
                "settings": dict(self._settings_provider()) if self._settings_provider else {},
            }
        )

    def execute_control(self, command: dict[str, Any]) -> dict[str, Any]:
        action = str(command.get("action", "")).strip().lower()
        if self._on_command is not None:
            handled = self._on_command(command)
            if handled.get("handled"):
                return handled

        if action == "pause":
            self.state.set_paused(True)
            self.state_machine.pause("dashboard_pause")
            return {"ok": True, "state": self.state_machine.state.value}
        if action == "stop":
            self.state.set_stopped(True)
            self.state.cancel_all("dashboard_emergency_stop")
            self.state_machine.stop("dashboard_emergency_stop")
            return {"ok": True, "state": self.state_machine.state.value}
        if action == "resume":
            self.state.set_paused(False)
            if self.state_machine.state == AgentState.STOPPED:
                self.state_machine.reset("dashboard_reset")
            elif self.state_machine.can_transition(AgentState.PLANNING):
                self.state_machine.transition(AgentState.PLANNING, "dashboard_resume")
            return {"ok": True, "state": self.state_machine.state.value}
        if action == "recording_start":
            sid = self.replay.start()
            return {"ok": True, "session_id": sid}
        if action == "recording_stop":
            path = self.replay.stop()
            return {"ok": True, "stopped": str(path) if path else None}
        if action == "recording_delete":
            sid = str(command.get("session_id", ""))
            return {"ok": self.replay.delete_recording(sid)}
        if action == "recipe_approve" and self.recipe_manager is not None:
            rid = str(command.get("recipe_id", ""))
            approved = bool(command.get("approved", True))
            rec = self.recipe_manager.set_approved(rid, approved)
            return {"ok": rec is not None, "recipe": rec.to_dict() if rec else None}
        if action == "recipe_delete" and self.recipe_manager is not None:
            rid = str(command.get("recipe_id", ""))
            return {"ok": self.recipe_manager.delete(rid)}
        return {"ok": False, "error": f"Unsupported action: {action!r}"}

    def _handle_runtime_event(self, event: TelemetryEvent) -> None:
        safe = redact_secrets(event.to_dict())
        category = str(safe.get("category", "system"))
        bucket = self._events_by_category.setdefault(category, [])
        bucket.append(safe)
        cap = (
            _PERCEPTION_BUFFER_CAP
            if category == EventCategory.PERCEPTION.value
            else _DEFAULT_CATEGORY_BUFFER_CAP
        )
        if len(bucket) > cap:
            del bucket[:-cap]
        self.replay.record(event)
        if self._ws_clients and self._loop is not None:
            frame = _encode_ws_text(json.dumps({"type": "event", "event": safe}, default=str))
            self._loop.call_soon_threadsafe(self._broadcast_bytes, frame)

    def _broadcast_bytes(self, frame: bytes) -> None:
        stale: list[asyncio.StreamWriter] = []
        for writer in self._ws_clients:
            if writer.is_closing():
                stale.append(writer)
                continue
            try:
                writer.write(frame)
            except Exception:
                stale.append(writer)
        for writer in stale:
            self._ws_clients.discard(writer)

    async def start(self) -> int:
        self._loop = asyncio.get_running_loop()
        self.event_bus.add_handler(self._event_bus_handler)
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        sock = self._server.sockets[0]
        self._bound_port = int(sock.getsockname()[1])
        return self._bound_port

    async def close(self) -> None:
        self.event_bus.remove_handler(self._event_bus_handler)
        for writer in list(self._ws_clients):
            writer.close()
        self._ws_clients.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _send_http(
        self,
        writer: asyncio.StreamWriter,
        status: int,
        reason: str,
        body: bytes,
        content_type: str = "application/json",
    ) -> None:
        headers = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(headers + body)
        await writer.drain()

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
        except Exception:
            writer.close()
            return

        lines = raw_head.decode("iso-8859-1").split("\r\n")
        if not lines or len(lines[0].split(" ")) < 2:
            writer.close()
            return
        method, target = lines[0].split(" ")[:2]
        parsed = urllib.parse.urlsplit(target)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if not self._origin_allowed(headers.get("origin")):
            await self._send_http(
                writer, 403, "Forbidden", json.dumps({"error": "Origin not allowed"}).encode()
            )
            writer.close()
            return

        # Health endpoint exposes no secrets or control.
        if path == "/health":
            await self._send_http(
                writer, 200, "OK", json.dumps({"ok": True, "state": self.state_machine.state.value}).encode()
            )
            writer.close()
            return

        # Static dashboard assets served without auth token (SPA itself prompts/uses token).
        if method == "GET" and not path.startswith("/api/") and path != "/ws" and self.static_dir:
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            candidate = (self.static_dir / rel).resolve()
            if str(candidate).startswith(str(self.static_dir.resolve())) and candidate.is_file():
                mime = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
                await self._send_http(writer, 200, "OK", candidate.read_bytes(), content_type=mime)
                writer.close()
                return

        if not self._token_valid(headers, query):
            await self._send_http(
                writer, 401, "Unauthorized", json.dumps({"error": "Invalid session token"}).encode()
            )
            writer.close()
            return

        if path == "/ws" and headers.get("upgrade", "").lower() == "websocket":
            ws_key = headers.get("sec-websocket-key", "")
            accept = _ws_accept_key(ws_key)
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
            writer.write(resp)
            await writer.drain()
            await self._handle_ws(reader, writer)
            return

        if path == "/api/state" and method == "GET":
            await self._send_http(
                writer, 200, "OK", json.dumps(self.build_snapshot(), default=str).encode()
            )
            writer.close()
            return

        if path.startswith("/api/replay/") and method == "GET":
            sid = urllib.parse.unquote(path[len("/api/replay/") :]).strip("/")
            try:
                events = self.replay.load_recording(sid)
            except FileNotFoundError:
                await self._send_http(
                    writer, 404, "Not Found", json.dumps({"error": "Recording not found"}).encode()
                )
                writer.close()
                return
            await self._send_http(
                writer, 200, "OK", json.dumps({"session_id": sid, "events": events}, default=str).encode()
            )
            writer.close()
            return

        if path == "/api/control" and method == "POST":
            length = int(headers.get("content-length", "0"))
            raw_body = await reader.readexactly(length) if length > 0 else b"{}"
            try:
                cmd = json.loads(raw_body.decode("utf-8"))
            except json.JSONDecodeError:
                await self._send_http(
                    writer, 400, "Bad Request", json.dumps({"error": "Invalid JSON"}).encode()
                )
                writer.close()
                return
            result = self.execute_control(cmd)
            self.event_bus.emit(
                "control_command",
                EventCategory.SYSTEM,
                payload={"action": cmd.get("action"), "ok": result.get("ok")},
            )
            await self._send_http(writer, 200, "OK", json.dumps(result, default=str).encode())
            writer.close()
            return

        await self._send_http(writer, 404, "Not Found", json.dumps({"error": "Not found"}).encode())
        writer.close()

    async def _handle_ws(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._ws_clients.add(writer)
        try:
            # Send initial live snapshot
            writer.write(_encode_ws_text(json.dumps(self.build_snapshot(), default=str)))
            await writer.drain()
            while True:
                frame = await _read_ws_frame(reader)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:  # close
                    break
                if opcode == 0x9:  # ping -> pong
                    writer.write(bytes([0x8A, len(payload)]) + payload)
                    await writer.drain()
                    continue
                if opcode == 0x1:  # text JSON command
                    try:
                        cmd = json.loads(payload.decode("utf-8"))
                    except json.JSONDecodeError:
                        continue
                    result = self.execute_control(cmd)
                    writer.write(
                        _encode_ws_text(json.dumps({"type": "ack", "result": result}, default=str))
                    )
                    await writer.drain()
        finally:
            self._ws_clients.discard(writer)
            writer.close()
