"""Configuration and action policy loading with validation and secret redaction."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple, Union

from reflex.contracts.policy import ActionPolicyConfig

PathLike = Union[str, Path]

_SENSITIVE_KEY_MARKERS = (
    "api_key",
    "apikey",
    "secret",
    "token",
    "password",
    "passcode",
    "credential",
    "authorization",
)

# Numeric usage telemetry keys contain the substring "token" but are never secrets.
_SAFE_TOKEN_COUNT_KEYS = frozenset(
    {
        "tokens_input",
        "tokens_output",
        "tokens_in",
        "tokens_out",
        "cache_read_tokens",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
    }
)

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_VALID_RUNTIME_MODES = frozenset({"dry_run", "observe_only", "live"})


def redact_secrets(data: Any) -> Any:
    """Recursively mask values whose mapping keys look like secrets or tokens."""
    if isinstance(data, Mapping):
        redacted: dict[str, Any] = {}
        for key, value in data.items():
            key_str = str(key)
            lowered = key_str.lower()
            if (
                lowered not in _SAFE_TOKEN_COUNT_KEYS
                and any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)
                and value
            ):
                redacted[key_str] = "[REDACTED]"
            else:
                redacted[key_str] = redact_secrets(value)
        return redacted
    if isinstance(data, list):
        return [redact_secrets(item) for item in data]
    if isinstance(data, tuple):
        return tuple(redact_secrets(item) for item in data)
    return data


def _strip_inline_comment(line: str) -> str:
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    if text == "" or text.lower() in ("null", "none", "~"):
        return None
    if text.lower() == "true":
        return True
    if text.lower() == "false":
        return False
    if (text.startswith('"') and text.endswith('"')) or (
        text.startswith("'") and text.endswith("'")
    ):
        return text[1:-1]
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def _parse_yaml_subset(content: str) -> Any:
    """Minimal safe YAML subset parser for offline environments lacking PyYAML."""
    lines: list[tuple[int, str]] = []
    for raw_line in content.splitlines():
        cleaned = _strip_inline_comment(raw_line)
        if not cleaned.strip():
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, cleaned.strip()))

    if not lines:
        return {}

    def parse_block(index: int, min_indent: int) -> tuple[Any, int]:
        if index >= len(lines):
            return {}, index
        indent, text = lines[index]
        if text.startswith("- "):
            return parse_list(index, indent)
        return parse_mapping(index, indent)

    def parse_list(index: int, list_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while index < len(lines):
            indent, text = lines[index]
            if indent < list_indent or not text.startswith("- "):
                break
            if indent > list_indent:
                raise ValueError(f"Unexpected indentation in YAML list: {text!r}")
            remainder = text[2:].strip()
            index += 1
            if not remainder:
                child, index = parse_block(index, list_indent + 1)
                items.append(child)
            elif ":" in remainder and not (
                (remainder.startswith('"') and remainder.endswith('"'))
                or (remainder.startswith("'") and remainder.endswith("'"))
            ):
                key_part, val_part = remainder.split(":", 1)
                item_map: dict[str, Any] = {}
                key = key_part.strip()
                if val_part.strip():
                    item_map[key] = _parse_scalar(val_part)
                else:
                    if index < len(lines) and lines[index][0] > list_indent:
                        child, index = parse_block(index, list_indent + 1)
                        item_map[key] = child
                    else:
                        item_map[key] = None
                while index < len(lines) and lines[index][0] > list_indent:
                    sub_indent, sub_text = lines[index]
                    if sub_text.startswith("- "):
                        raise ValueError(f"Unexpected nested list item: {sub_text!r}")
                    sub_map, index = parse_mapping(index, sub_indent)
                    item_map.update(sub_map)
                    break
                items.append(item_map)
            else:
                items.append(_parse_scalar(remainder))
        return items, index

    def parse_mapping(index: int, map_indent: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        while index < len(lines):
            indent, text = lines[index]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise ValueError(f"Unexpected indentation in YAML mapping: {text!r}")
            if text.startswith("- "):
                break
            if ":" not in text:
                raise ValueError(f"Expected 'key: value' in YAML line: {text!r}")
            key_part, val_part = text.split(":", 1)
            key = key_part.strip()
            index += 1
            if val_part.strip():
                mapping[key] = _parse_scalar(val_part)
            else:
                if index < len(lines) and lines[index][0] > map_indent:
                    child, index = parse_block(index, map_indent + 1)
                    mapping[key] = child
                else:
                    mapping[key] = None
        return mapping, index

    parsed, final_index = parse_block(0, lines[0][0])
    if final_index != len(lines):
        raise ValueError(f"Unparsed YAML trailing content at: {lines[final_index][1]!r}")
    return parsed


def load_yaml_file(path: PathLike) -> Mapping[str, Any]:
    """Load a YAML mapping safely using PyYAML if available, else the built-in subset parser."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {file_path}")
    text = file_path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        data = _parse_yaml_subset(text)
    else:
        data = yaml.safe_load(text) or {}
    if not isinstance(data, Mapping):
        raise ValueError(f"Expected YAML mapping in {file_path}, got {type(data).__name__}")
    return data


@dataclass(frozen=True)
class RuntimeConfig:
    mode: str = "dry_run"
    target_fps: int = 30
    max_inference_rps: float = 2.0
    latest_frame_capacity: int = 1
    action_channel_capacity: int = 8
    intent_queue_capacity: int = 32
    event_subscriber_capacity: int = 256
    interrupt_target_ms: int = 100
    validation_target_ms: int = 100
    first_action_target_ms: int = 1000

    def __post_init__(self) -> None:
        if self.mode not in _VALID_RUNTIME_MODES:
            raise ValueError(
                f"Invalid runtime.mode {self.mode!r}; expected one of {sorted(_VALID_RUNTIME_MODES)}"
            )
        if self.target_fps <= 0:
            raise ValueError(f"target_fps must be > 0, got {self.target_fps}")
        if self.max_inference_rps <= 0:
            raise ValueError(f"max_inference_rps must be > 0, got {self.max_inference_rps}")
        if self.latest_frame_capacity != 1:
            raise ValueError(
                "latest_frame_capacity must be 1 (PRD FR-01/FR-02 latest-frame slot)"
            )
        for name in (
            "action_channel_capacity",
            "intent_queue_capacity",
            "event_subscriber_capacity",
            "interrupt_target_ms",
            "validation_target_ms",
            "first_action_target_ms",
        ):
            val = getattr(self, name)
            if val <= 0:
                raise ValueError(f"{name} must be > 0, got {val}")


@dataclass(frozen=True)
class PerceptionConfig:
    capture_backend: str = "fake"
    selected_display_index: int = 0
    selected_window_title: Optional[str] = None
    change_threshold: float = 0.02
    region_change_threshold: float = 0.05
    downsample_width: int = 320
    downsample_height: int = 180
    coalesce_window_ms: int = 40

    def __post_init__(self) -> None:
        if self.capture_backend not in ("fake", "mss"):
            raise ValueError(f"Unsupported capture_backend: {self.capture_backend!r}")
        if not (0.0 <= self.change_threshold <= 1.0):
            raise ValueError("change_threshold must be in [0.0, 1.0]")
        if not (0.0 <= self.region_change_threshold <= 1.0):
            raise ValueError("region_change_threshold must be in [0.0, 1.0]")
        if self.downsample_width <= 0 or self.downsample_height <= 0:
            raise ValueError("downsample dimensions must be > 0")
        if self.coalesce_window_ms < 0:
            raise ValueError("coalesce_window_ms must be >= 0")


@dataclass(frozen=True)
class VoiceConfig:
    enabled: bool = False
    stt_provider: str = "mock"
    microphone_device: Optional[str] = None
    vosk_model_path: Optional[str] = None
    speech_end_silence_ms: int = 450
    partial_debounce_ms: int = 120
    resume_policy: str = "revalidate_and_confirm"

    def __post_init__(self) -> None:
        if self.stt_provider not in ("mock", "vosk"):
            raise ValueError(f"Unsupported stt_provider: {self.stt_provider!r}")
        if self.speech_end_silence_ms < 0 or self.partial_debounce_ms < 0:
            raise ValueError("Voice timing thresholds must be >= 0")


@dataclass(frozen=True)
class InferenceConfig:
    provider: str = "mock"
    model_id: str = "mock-deterministic-v1"
    timeout_seconds: float = 15.0
    max_retries: int = 2
    enable_streaming: bool = True
    enable_prompt_caching: bool = True
    per_task_budget_usd: float = 0.50
    daily_budget_usd: float = 5.00

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.per_task_budget_usd < 0 or self.daily_budget_usd < 0:
            raise ValueError("Inference budgets must be >= 0")


@dataclass(frozen=True)
class ExecutionConfig:
    dry_run: bool = True
    require_explicit_live_activation: bool = True
    preview_delay_ms: int = 150
    approval_timeout_seconds: float = 60.0
    max_recovery_retries: int = 2

    def __post_init__(self) -> None:
        if self.preview_delay_ms < 0:
            raise ValueError("preview_delay_ms must be >= 0")
        if self.approval_timeout_seconds <= 0:
            raise ValueError("approval_timeout_seconds must be > 0")
        if self.max_recovery_retries < 0:
            raise ValueError("max_recovery_retries must be >= 0")


@dataclass(frozen=True)
class OverlayConfig:
    enabled: bool = False
    exclude_from_capture: bool = True


@dataclass(frozen=True)
class PersistenceConfig:
    sqlite_path: str = "data/reflex.sqlite3"
    telemetry_jsonl_path: str = "logs/events.jsonl"
    record_raw_screenshots: bool = False
    record_raw_audio: bool = False
    redact_sensitive_fields: bool = True


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    allowed_origins: Tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")

    def __post_init__(self) -> None:
        if self.host not in _LOOPBACK_HOSTS:
            raise ValueError(
                f"Server host must be loopback for local security, got {self.host!r}"
            )
        if not (1 <= self.port <= 65535):
            raise ValueError(f"Server port must be in 1..65535, got {self.port}")


@dataclass(frozen=True)
class RuntimeSettings:
    """Top-level validated configuration loaded from YAML + non-secret env overrides."""

    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    perception: PerceptionConfig = field(default_factory=PerceptionConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    inference: InferenceConfig = field(default_factory=InferenceConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    persistence: PersistenceConfig = field(default_factory=PersistenceConfig)
    server: ServerConfig = field(default_factory=ServerConfig)

    def __post_init__(self) -> None:
        if self.runtime.mode == "live" and self.execution.dry_run:
            raise ValueError(
                "runtime.mode='live' conflicts with execution.dry_run=true; "
                "explicitly disable dry_run to activate live execution"
            )

    def to_safe_dict(self) -> dict[str, Any]:
        """Serialize settings with secret redaction applied."""
        raw = {
            "runtime": self.runtime.__dict__,
            "perception": self.perception.__dict__,
            "voice": self.voice.__dict__,
            "inference": self.inference.__dict__,
            "execution": self.execution.__dict__,
            "overlay": self.overlay.__dict__,
            "persistence": self.persistence.__dict__,
            "server": {
                "host": self.server.host,
                "port": self.server.port,
                "allowed_origins": list(self.server.allowed_origins),
            },
        }
        return redact_secrets(raw)


def _as_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def load_dotenv(path: PathLike = ".env", *, override: bool = False) -> int:
    """Safely load KEY=VALUE pairs from a local .env file without extra dependencies.

    Existing process environment variables are preserved unless `override=True`.
    Returns the number of variables loaded.
    """
    env_path = Path(path)
    if not env_path.is_file():
        return 0
    loaded = 0
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and (
            (value.startswith('"') and value.endswith('"'))
            or (value.startswith("'") and value.endswith("'"))
        ):
            value = value[1:-1]
        if override or key not in os.environ:
            os.environ[key] = value
            loaded += 1
    return loaded


def load_settings(
    path: PathLike = "config/settings.yaml",
    env: Optional[Mapping[str, str]] = None,
) -> RuntimeSettings:
    """Load, override from env, and validate RuntimeSettings."""
    data = load_yaml_file(path)
    environ = os.environ if env is None else env

    rt_data = dict(data.get("runtime", {}))
    if "REFLEX_MODE" in environ:
        rt_data["mode"] = environ["REFLEX_MODE"].strip()

    perc_data = dict(data.get("perception", {}))
    voice_data = dict(data.get("voice", {}))
    if "REFLEX_STT_PROVIDER" in environ:
        voice_data["stt_provider"] = environ["REFLEX_STT_PROVIDER"].strip()
    if "REFLEX_VOSK_MODEL_PATH" in environ and environ["REFLEX_VOSK_MODEL_PATH"].strip():
        voice_data["vosk_model_path"] = environ["REFLEX_VOSK_MODEL_PATH"].strip()

    inf_data = dict(data.get("inference", {}))
    if "REFLEX_MODEL_PROVIDER" in environ:
        inf_data["provider"] = environ["REFLEX_MODEL_PROVIDER"].strip()
    if "REFLEX_MODEL_ID" in environ:
        inf_data["model_id"] = environ["REFLEX_MODEL_ID"].strip()

    exec_data = dict(data.get("execution", {}))
    overlay_data = dict(data.get("overlay", {}))

    pers_data = dict(data.get("persistence", {}))
    if "REFLEX_DB_PATH" in environ:
        pers_data["sqlite_path"] = environ["REFLEX_DB_PATH"].strip()
    if "REFLEX_TELEMETRY_PATH" in environ:
        pers_data["telemetry_jsonl_path"] = environ["REFLEX_TELEMETRY_PATH"].strip()
    if "REFLEX_RECORD_RAW_MEDIA" in environ:
        record = _as_bool(environ["REFLEX_RECORD_RAW_MEDIA"])
        pers_data["record_raw_screenshots"] = record
        pers_data["record_raw_audio"] = record

    srv_data = dict(data.get("server", {}))
    if "REFLEX_WS_HOST" in environ:
        srv_data["host"] = environ["REFLEX_WS_HOST"].strip()
    if "REFLEX_WS_PORT" in environ:
        srv_data["port"] = int(environ["REFLEX_WS_PORT"].strip())
    if "allowed_origins" in srv_data:
        srv_data["allowed_origins"] = tuple(str(o) for o in srv_data["allowed_origins"])

    return RuntimeSettings(
        runtime=RuntimeConfig(**rt_data),
        perception=PerceptionConfig(**perc_data),
        voice=VoiceConfig(**voice_data),
        inference=InferenceConfig(**inf_data),
        execution=ExecutionConfig(**exec_data),
        overlay=OverlayConfig(**overlay_data),
        persistence=PersistenceConfig(**pers_data),
        server=ServerConfig(**srv_data),
    )


def load_action_policy(path: PathLike = "config/action_policy.yaml") -> ActionPolicyConfig:
    """Load and validate the local authoritative action policy configuration."""
    data = load_yaml_file(path)
    return ActionPolicyConfig.from_dict(data)
