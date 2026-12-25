"""Streaming audio input, local VAD, STT adapters, and microphone state management."""

from __future__ import annotations

import json
import math
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional, Sequence

from reflex.contracts.intent import TranscriptKind, TranscriptSegment
from reflex.contracts.time import monotonic_ns


class MicrophoneState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    MUTED = "muted"
    DISCONNECTED = "disconnected"
    PERMISSION_DENIED = "permission_denied"


class AudioError(RuntimeError):
    """Generic microphone/audio stream failure."""


class AudioPermissionError(AudioError):
    """Raised when macOS Microphone permission is denied."""


class AudioDisconnectedError(AudioError):
    """Raised when the selected microphone disconnects during capture."""


@dataclass(frozen=True)
class AudioChunk:
    """16-bit PCM mono audio chunk stamped with a monotonic clock."""

    pcm16: bytes
    sample_rate: int
    monotonic_ns: int

    def rms_energy(self) -> float:
        """Compute normalized RMS energy in [0.0, 1.0]."""
        count = len(self.pcm16) // 2
        if count == 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", self.pcm16[: count * 2])
        sq = sum(s * s for s in samples)
        return math.sqrt(sq / count) / 32768.0


def make_pcm16_tone(duration_ms: int, amplitude: float = 0.25, sample_rate: int = 16000) -> bytes:
    """Generate deterministic PCM16 audio frames for testing VAD."""
    n = max(1, int(sample_rate * duration_ms / 1000))
    amp = max(-1.0, min(1.0, amplitude))
    val = int(amp * 32767)
    # Alternating polarity gives exact RMS = |amp| with non-zero energy.
    samples = [val if (i % 2 == 0) else -val for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


class VoiceActivityDetector:
    """Local energy-based VAD with onset debounce and speech-end silence detection."""

    def __init__(
        self,
        *,
        energy_threshold: float = 0.03,
        onset_chunks: int = 1,
        speech_end_silence_ms: float = 450.0,
    ) -> None:
        self.energy_threshold = energy_threshold
        self.onset_chunks = max(1, onset_chunks)
        self.speech_end_silence_ms = max(0.0, speech_end_silence_ms)
        self._active = False
        self._consecutive_loud = 0
        self._silence_started_ns: Optional[int] = None

    @property
    def is_speaking(self) -> bool:
        return self._active

    def reset(self) -> None:
        self._active = False
        self._consecutive_loud = 0
        self._silence_started_ns = None

    def process(self, chunk: AudioChunk) -> str:
        """Return one of: 'none', 'speech_start', 'speech_continue', 'speech_end'."""
        energy = chunk.rms_energy()
        if energy >= self.energy_threshold:
            self._silence_started_ns = None
            if not self._active:
                self._consecutive_loud += 1
                if self._consecutive_loud >= self.onset_chunks:
                    self._active = True
                    return "speech_start"
                return "none"
            return "speech_continue"

        self._consecutive_loud = 0
        if not self._active:
            return "none"
        if self._silence_started_ns is None:
            self._silence_started_ns = chunk.monotonic_ns
            return "speech_continue"
        elapsed_ms = (chunk.monotonic_ns - self._silence_started_ns) / 1_000_000.0
        if elapsed_ms >= self.speech_end_silence_ms:
            self._active = False
            self._silence_started_ns = None
            return "speech_end"
        return "speech_continue"


class StreamingSTTAdapter(ABC):
    """Provider-independent streaming Speech-To-Text interface."""

    @abstractmethod
    def accept_audio(
        self, chunk: AudioChunk, utterance_id: str, start_ns: int
    ) -> Optional[TranscriptSegment]:
        """Process one audio chunk and optionally emit a partial or final segment."""

    @abstractmethod
    def finalize(self, utterance_id: str, start_ns: int, end_ns: int) -> Optional[TranscriptSegment]:
        """Flush and return the final transcript for the current utterance."""

    def reset(self) -> None:
        """Reset recognizer state between utterances."""


class MockSTTAdapter(StreamingSTTAdapter):
    """Deterministic STT adapter driven by scripted partial/final utterances."""

    def __init__(self, script: Optional[Sequence[tuple[str, bool]]] = None) -> None:
        self._script: list[tuple[str, bool]] = list(script or ())
        self._cursor = 0
        self._last_text = ""

    def queue_segment(self, text: str, *, is_final: bool = False) -> None:
        self._script.append((text, is_final))

    def accept_audio(
        self, chunk: AudioChunk, utterance_id: str, start_ns: int
    ) -> Optional[TranscriptSegment]:
        if self._cursor >= len(self._script):
            return None
        text, is_final = self._script[self._cursor]
        self._cursor += 1
        self._last_text = text
        return TranscriptSegment(
            utterance_id=utterance_id,
            kind=TranscriptKind.FINAL if is_final else TranscriptKind.PARTIAL,
            text=text,
            start_monotonic_ns=start_ns,
            end_monotonic_ns=max(start_ns, chunk.monotonic_ns),
            confidence=0.92 if is_final else 0.72,
            is_final_for_utterance=is_final,
        )

    def finalize(self, utterance_id: str, start_ns: int, end_ns: int) -> Optional[TranscriptSegment]:
        text = self._last_text.strip()
        self._last_text = ""
        if not text:
            return None
        return TranscriptSegment(
            utterance_id=utterance_id,
            kind=TranscriptKind.FINAL,
            text=text,
            start_monotonic_ns=start_ns,
            end_monotonic_ns=max(start_ns, end_ns),
            confidence=0.92,
            is_final_for_utterance=True,
        )

    def reset(self) -> None:
        self._last_text = ""


class VoskSTTAdapter(StreamingSTTAdapter):
    """Real local Vosk streaming STT adapter (requires `vosk` and local model directory)."""

    def __init__(self, model_path: str, sample_rate: int = 16000) -> None:
        self.model_path = model_path
        self.sample_rate = sample_rate
        self._recognizer: Optional[object] = None

    def _ensure_recognizer(self) -> object:
        if self._recognizer is not None:
            return self._recognizer
        try:
            from vosk import KaldiRecognizer, Model  # type: ignore[import-untyped]
        except ImportError as exc:
            raise AudioError(
                "Vosk backend requires optional dependency 'vosk' "
                "(install with `pip install -e .[voice]`)."
            ) from exc
        model = Model(self.model_path)
        self._recognizer = KaldiRecognizer(model, self.sample_rate)
        return self._recognizer

    def accept_audio(
        self, chunk: AudioChunk, utterance_id: str, start_ns: int
    ) -> Optional[TranscriptSegment]:
        rec = self._ensure_recognizer()
        accepted = getattr(rec, "AcceptWaveform")(chunk.pcm16)
        if accepted:
            parsed = json.loads(getattr(rec, "Result")())
            text = str(parsed.get("text", "")).strip()
            if not text:
                return None
            return TranscriptSegment(
                utterance_id=utterance_id,
                kind=TranscriptKind.FINAL,
                text=text,
                start_monotonic_ns=start_ns,
                end_monotonic_ns=max(start_ns, chunk.monotonic_ns),
                is_final_for_utterance=True,
            )
        parsed = json.loads(getattr(rec, "PartialResult")())
        partial = str(parsed.get("partial", "")).strip()
        if not partial:
            return None
        return TranscriptSegment(
            utterance_id=utterance_id,
            kind=TranscriptKind.PARTIAL,
            text=partial,
            start_monotonic_ns=start_ns,
            end_monotonic_ns=max(start_ns, chunk.monotonic_ns),
            is_final_for_utterance=False,
        )

    def finalize(self, utterance_id: str, start_ns: int, end_ns: int) -> Optional[TranscriptSegment]:
        if self._recognizer is None:
            return None
        parsed = json.loads(getattr(self._recognizer, "FinalResult")())
        text = str(parsed.get("text", "")).strip()
        if not text:
            return None
        return TranscriptSegment(
            utterance_id=utterance_id,
            kind=TranscriptKind.FINAL,
            text=text,
            start_monotonic_ns=start_ns,
            end_monotonic_ns=max(start_ns, end_ns),
            is_final_for_utterance=True,
        )

    def reset(self) -> None:
        if self._recognizer is not None:
            reset_fn = getattr(self._recognizer, "Reset", None)
            if callable(reset_fn):
                reset_fn()


def list_microphones() -> list[dict[str, object]]:
    """List available input audio devices using sounddevice when installed."""
    try:
        import sounddevice as sd  # type: ignore[import-untyped]
    except ImportError:
        return []
    devices = []
    for idx, dev in enumerate(sd.query_devices()):
        if int(dev.get("max_input_channels", 0)) > 0:
            devices.append(
                {
                    "index": idx,
                    "name": str(dev.get("name", f"Device {idx}")),
                    "sample_rate": float(dev.get("default_samplerate", 16000)),
                }
            )
    return devices


def resample_pcm16_mono(pcm16: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Resample mono 16-bit PCM bytes from `src_rate` to `dst_rate` using pure stdlib."""
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate:
        return pcm16
    count = len(pcm16) // 2
    if count == 0:
        return b""
    samples = struct.unpack(f"<{count}h", pcm16[: count * 2])
    if src_rate % dst_rate == 0:
        step = src_rate // dst_rate
        # Box-filter decimation avoids aliasing for exact integer ratios (e.g. 48000 -> 16000).
        out = [
            sum(samples[i : i + step]) // min(step, count - i)
            for i in range(0, count, step)
            if i + step <= count
        ]
        return struct.pack(f"<{len(out)}h", *out)
    out_len = max(1, int(round(count * dst_rate / src_rate)))
    ratio = src_rate / float(dst_rate)
    out_samples: list[int] = []
    for i in range(out_len):
        pos = i * ratio
        idx = int(pos)
        if idx + 1 < count:
            frac = pos - idx
            val = int(round(samples[idx] * (1.0 - frac) + samples[idx + 1] * frac))
        else:
            val = samples[min(idx, count - 1)]
        out_samples.append(max(-32768, min(32767, val)))
    return struct.pack(f"<{len(out_samples)}h", *out_samples)


class SoundDeviceChunkReader:
    """Real sounddevice wrapper raising clear errors on permission denial or disconnect.

    Automatically falls back to the input device's native sample rate (e.g. 48 kHz on
    macOS MacBook Pro Microphone) and resamples down to `sample_rate` (16 kHz) when
    CoreAudio/PortAudio rejects 16 kHz directly (`PaErrorCode -9986`).
    """

    def __init__(
        self,
        device: Optional[str] = None,
        sample_rate: int = 16000,
        chunk_frames: int = 800,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.device = device
        self.sample_rate = sample_rate
        self.chunk_frames = chunk_frames
        self._capture_rate = sample_rate
        self._capture_frames = chunk_frames
        self._clock_ns = clock_ns
        self._stream: Optional[object] = None

    @property
    def capture_rate(self) -> int:
        return self._capture_rate

    def _open_stream(self, sd: object, rate: int, frames: int) -> object:
        stream = getattr(sd, "RawInputStream")(
            samplerate=rate,
            blocksize=frames,
            device=self.device,
            channels=1,
            dtype="int16",
        )
        getattr(stream, "start")()
        return stream

    def open(self) -> None:
        try:
            import sounddevice as sd  # type: ignore[import-untyped]
        except ImportError as exc:
            raise AudioError(
                "sounddevice is not installed (install with `pip install -e .[voice]`)."
            ) from exc
        try:
            self._stream = self._open_stream(sd, self.sample_rate, self.chunk_frames)
            self._capture_rate = self.sample_rate
            self._capture_frames = self.chunk_frames
            return
        except Exception as first_exc:  # noqa: BLE001
            msg = str(first_exc).lower()
            if "permission" in msg or "denied" in msg or "not authorized" in msg:
                raise AudioPermissionError(
                    "Microphone permission denied. Enable it in macOS System Settings -> "
                    "Privacy & Security -> Microphone."
                ) from first_exc
            # Try device native sample rate (macOS CoreAudio frequently requires 48000 Hz).
            try:
                dev_info = sd.query_devices(self.device, kind="input")
                native_rate = int(round(float(dev_info.get("default_samplerate", 48000))))
            except Exception:
                native_rate = 48000
            if native_rate != self.sample_rate and native_rate > 0:
                native_frames = max(
                    1, int(round(self.chunk_frames * native_rate / float(self.sample_rate)))
                )
                try:
                    self._stream = self._open_stream(sd, native_rate, native_frames)
                    self._capture_rate = native_rate
                    self._capture_frames = native_frames
                    return
                except Exception as retry_exc:  # noqa: BLE001
                    raise AudioDisconnectedError(
                        f"Failed to open microphone (tried {self.sample_rate}Hz and {native_rate}Hz): {retry_exc}"
                    ) from retry_exc
            raise AudioDisconnectedError(f"Failed to open microphone: {first_exc}") from first_exc

    def read_chunk(self) -> AudioChunk:
        if self._stream is None:
            raise AudioDisconnectedError("Microphone stream is not open")
        try:
            data, overflowed = getattr(self._stream, "read")(self._capture_frames)
            _ = overflowed
        except Exception as exc:  # noqa: BLE001
            raise AudioDisconnectedError(f"Microphone disconnected: {exc}") from exc
        raw_bytes = bytes(data)
        if self._capture_rate != self.sample_rate:
            raw_bytes = resample_pcm16_mono(raw_bytes, self._capture_rate, self.sample_rate)
        return AudioChunk(
            pcm16=raw_bytes,
            sample_rate=self.sample_rate,
            monotonic_ns=self._clock_ns(),
        )

    def close(self) -> None:
        if self._stream is not None:
            stop_fn = getattr(self._stream, "stop", None)
            close_fn = getattr(self._stream, "close", None)
            if callable(stop_fn):
                stop_fn()
            if callable(close_fn):
                close_fn()
            self._stream = None
