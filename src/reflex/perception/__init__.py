"""Perception subsystem: screen capture, change detection, voice/STT, pointer tracking."""

from __future__ import annotations

from reflex.perception.change_detector import ChangeDetector, ChangeDetectorConfig
from reflex.perception.images import (
    RawImage,
    dhash64,
    hamming_similarity,
    mean_abs_diff,
    region_similarity,
)
from reflex.perception.interruption import InterruptionController, VoiceControllerConfig
from reflex.perception.screen_capture import (
    CaptureError,
    CapturePermissionError,
    FakeScreenSource,
    MSSScreenSource,
    ScreenSource,
)
from reflex.perception.voice_listener import (
    AudioChunk,
    AudioDisconnectedError,
    AudioError,
    AudioPermissionError,
    MicrophoneState,
    MockSTTAdapter,
    SoundDeviceChunkReader,
    StreamingSTTAdapter,
    VoiceActivityDetector,
    VoskSTTAdapter,
    list_microphones,
    make_pcm16_tone,
)

__all__ = [
    "AudioChunk",
    "AudioDisconnectedError",
    "AudioError",
    "AudioPermissionError",
    "CaptureError",
    "CapturePermissionError",
    "ChangeDetector",
    "ChangeDetectorConfig",
    "FakeScreenSource",
    "InterruptionController",
    "MSSScreenSource",
    "MicrophoneState",
    "MockSTTAdapter",
    "RawImage",
    "ScreenSource",
    "SoundDeviceChunkReader",
    "StreamingSTTAdapter",
    "VoiceActivityDetector",
    "VoiceControllerConfig",
    "VoskSTTAdapter",
    "dhash64",
    "hamming_similarity",
    "list_microphones",
    "make_pcm16_tone",
    "mean_abs_diff",
    "region_similarity",
]
