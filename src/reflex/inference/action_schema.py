"""Strict schema validation and safe streaming JSON buffering for action proposals."""

from __future__ import annotations

import json
from typing import Any, Mapping, Optional

from reflex.contracts.actions import ActionProposal, ActionType, AdvisoryRisk
from reflex.contracts.time import monotonic_ns


ALLOWED_ACTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action", "target_description"],
    "properties": {
        "action": {"type": "string", "enum": [a.value for a in ActionType]},
        "x": {"type": ["integer", "null"]},
        "y": {"type": ["integer", "null"]},
        "element_ref": {"type": ["string", "null"]},
        "text": {"type": ["string", "null"]},
        "key": {"type": ["string", "null"]},
        "keys": {"type": "array", "items": {"type": "string"}},
        "scroll_dx": {"type": "integer"},
        "scroll_dy": {"type": "integer"},
        "wait_ms": {"type": "integer", "minimum": 0},
        "target_description": {"type": "string", "minLength": 1},
        "target_window_id": {"type": ["string", "null"]},
        "risk": {"type": "string", "enum": [r.value for r in AdvisoryRisk]},
    },
}


class ActionSchemaError(ValueError):
    """Raised when model output cannot be parsed into a strictly valid ActionProposal."""


_KNOWN_KEYS = frozenset(ALLOWED_ACTIONS_SCHEMA["properties"].keys()) | {
    "screen_revision",
    "intent_revision",
    "request_id",
    "advisory_risk",
}


def parse_action_json(
    raw_text: str,
    *,
    request_id: str,
    default_screen_revision: int,
    default_intent_revision: int,
    default_window_id: Optional[str] = None,
) -> ActionProposal:
    """Strictly parse a complete JSON string into a validated ActionProposal.

    Model-supplied revisions cannot spoof authority beyond the originating request;
    we preserve the request's authoritative `intent_revision` and `screen_revision`
    unless explicitly provided as matching integers.
    """
    text = raw_text.strip()
    if text.startswith("```"):
        # Strip optional markdown code fences emitted by some models
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ActionSchemaError(f"Malformed action JSON: {exc}") from exc

    if not isinstance(parsed, Mapping):
        raise ActionSchemaError(f"Expected JSON object for action, got {type(parsed).__name__}")

    return validate_action_dict(
        parsed,
        request_id=request_id,
        screen_revision=default_screen_revision,
        intent_revision=default_intent_revision,
        default_window_id=default_window_id,
    )


def validate_action_dict(
    data: Mapping[str, Any],
    *,
    request_id: str,
    screen_revision: int,
    intent_revision: int,
    default_window_id: Optional[str] = None,
) -> ActionProposal:
    """Validate a raw dictionary into a strict ActionProposal."""
    unknown = set(data.keys()) - _KNOWN_KEYS
    if unknown:
        raise ActionSchemaError(f"Unexpected action fields: {sorted(unknown)}")

    raw_action = data.get("action")
    if not isinstance(raw_action, str):
        raise ActionSchemaError("Action field 'action' must be a string")
    try:
        action = ActionType(raw_action)
    except ValueError as exc:
        raise ActionSchemaError(f"Unsupported action type: {raw_action!r}") from exc

    target_desc = data.get("target_description")
    if not isinstance(target_desc, str) or not target_desc.strip():
        raise ActionSchemaError("Field 'target_description' must be a non-empty string")

    raw_risk = data.get("advisory_risk", data.get("risk", AdvisoryRisk.MEDIUM.value))
    try:
        risk = AdvisoryRisk(str(raw_risk))
    except ValueError as exc:
        raise ActionSchemaError(f"Invalid advisory risk label: {raw_risk!r}") from exc

    # Prevent model from injecting non-integer coordinates/scrolls/wait values.
    def _opt_int(field_name: str) -> Optional[int]:
        val = data.get(field_name)
        if val is None:
            return None
        if isinstance(val, bool) or not isinstance(val, int):
            raise ActionSchemaError(f"Field '{field_name}' must be an integer or null")
        return val

    raw_keys = data.get("keys", ())
    if raw_keys is None:
        keys: tuple[str, ...] = ()
    elif isinstance(raw_keys, list) and all(isinstance(k, str) and k for k in raw_keys):
        keys = tuple(raw_keys)
    elif isinstance(raw_keys, tuple) and all(isinstance(k, str) and k for k in raw_keys):
        keys = raw_keys
    else:
        raise ActionSchemaError("Field 'keys' must be a list of non-empty strings")

    # Authoritative revisions come from the originating request context, never trusted blind.
    prop_screen_rev = _opt_int("screen_revision")
    prop_intent_rev = _opt_int("intent_revision")
    resolved_screen = screen_revision if prop_screen_rev is None else prop_screen_rev
    resolved_intent = intent_revision if prop_intent_rev is None else prop_intent_rev

    try:
        return ActionProposal(
            request_id=request_id,
            action=action,
            screen_revision=resolved_screen,
            intent_revision=resolved_intent,
            target_description=target_desc.strip(),
            advisory_risk=risk,
            x=_opt_int("x"),
            y=_opt_int("y"),
            element_ref=data.get("element_ref"),
            text=data.get("text"),
            key=data.get("key"),
            keys=keys,
            scroll_dx=_opt_int("scroll_dx") or 0,
            scroll_dy=_opt_int("scroll_dy") or 0,
            wait_ms=_opt_int("wait_ms") or 0,
            target_window_id=data.get("target_window_id") or default_window_id,
            created_monotonic_ns=monotonic_ns(),
        )
    except ValueError as exc:
        raise ActionSchemaError(str(exc)) from exc


class StreamingActionBuffer:
    """Buffers streamed text chunks until a complete, schema-valid action JSON is ready."""

    def __init__(self, max_bytes: int = 32768) -> None:
        self._max_bytes = max_bytes
        self._chunks: list[str] = []
        self._size = 0

    def append(self, chunk: str) -> None:
        self._size += len(chunk.encode("utf-8"))
        if self._size > self._max_bytes:
            raise ActionSchemaError(f"Streaming action exceeded {self._max_bytes} bytes")
        self._chunks.append(chunk)

    def current_text(self) -> str:
        return "".join(self._chunks)

    def try_parse(
        self,
        *,
        request_id: str,
        screen_revision: int,
        intent_revision: int,
        default_window_id: Optional[str] = None,
    ) -> Optional[ActionProposal]:
        text = self.current_text().strip()
        if not (text.startswith("{") and text.endswith("}")):
            return None
        try:
            return parse_action_json(
                text,
                request_id=request_id,
                default_screen_revision=screen_revision,
                default_intent_revision=intent_revision,
                default_window_id=default_window_id,
            )
        except ActionSchemaError:
            return None

    def finalize(
        self,
        *,
        request_id: str,
        screen_revision: int,
        intent_revision: int,
        default_window_id: Optional[str] = None,
    ) -> ActionProposal:
        return parse_action_json(
            self.current_text(),
            request_id=request_id,
            default_screen_revision=screen_revision,
            default_intent_revision=intent_revision,
            default_window_id=default_window_id,
        )
