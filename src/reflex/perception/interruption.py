"""Interruption controller handling voice onset, mid-sentence corrections, mute, and stop."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Optional

from reflex.contracts.intent import IntentRevision, IntentSource, TranscriptKind, TranscriptSegment
from reflex.contracts.telemetry import EventCategory, EventSeverity
from reflex.contracts.time import monotonic_ns
from reflex.perception.voice_listener import (
    AudioChunk,
    AudioDisconnectedError,
    AudioPermissionError,
    MicrophoneState,
    StreamingSTTAdapter,
    VoiceActivityDetector,
)
from reflex.runtime.event_bus import EventBus
from reflex.runtime.shared_state import SharedRuntimeState
from reflex.runtime.state_machine import AgentState, StateMachine
from reflex.telemetry.metrics import MetricsCollector

if TYPE_CHECKING:
    from reflex.runtime.scheduler import PriorityScheduler


# Common filler / non-actionable utterances that should not authorize blind resume.
_NOISE_PHRASES = frozenset({"", "uh", "um", "hmm", "ah", "er", "like"})


@dataclass(frozen=True)
class VoiceControllerConfig:
    speech_end_silence_ms: float = 450.0
    partial_debounce_ms: float = 120.0
    resume_policy: str = "revalidate_and_confirm"  # revalidate_and_confirm | stay_paused
    min_actionable_chars: int = 2
    energy_threshold: float = 0.03


class InterruptionController:
    """Connects streaming audio/STT and typed commands to intent revisions and fast pause/stop."""

    def __init__(
        self,
        *,
        shared_state: SharedRuntimeState,
        state_machine: StateMachine,
        scheduler: PriorityScheduler,
        event_bus: EventBus,
        metrics: MetricsCollector,
        stt_adapter: StreamingSTTAdapter,
        config: Optional[VoiceControllerConfig] = None,
        clock_ns: Callable[[], int] = monotonic_ns,
    ) -> None:
        self.state = shared_state
        self.state_machine = state_machine
        self.scheduler = scheduler
        self.event_bus = event_bus
        self.metrics = metrics
        self.stt = stt_adapter
        self.config = config or VoiceControllerConfig()
        self._clock_ns = clock_ns
        self.vad = VoiceActivityDetector(
            energy_threshold=self.config.energy_threshold,
            speech_end_silence_ms=self.config.speech_end_silence_ms,
        )
        self._mic_state = MicrophoneState.IDLE
        self._muted = False
        self._current_utterance_id: Optional[str] = None
        self._utterance_start_ns: int = 0
        self._last_partial_emit_ns: int = 0
        self._last_partial_text: str = ""
        self._speech_end_ns: Optional[int] = None
        self._emergency_stop_callback: Optional[Callable[[str], None]] = None

    @property
    def mic_state(self) -> MicrophoneState:
        return self._mic_state

    @property
    def muted(self) -> bool:
        return self._muted

    def bind_emergency_stop(self, callback: Callable[[str], None]) -> None:
        """Bind a model-independent emergency stop handler (e.g., runtime.request_stop)."""
        self._emergency_stop_callback = callback

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        if muted:
            self._mic_state = MicrophoneState.MUTED
            self.vad.reset()
            self._current_utterance_id = None
        elif self._mic_state == MicrophoneState.MUTED:
            self._mic_state = MicrophoneState.IDLE
        self.event_bus.emit(
            "microphone_state_changed",
            EventCategory.VOICE,
            payload={"mic_state": self._mic_state.value, "muted": self._muted},
        )

    def handle_audio_error(self, error: Exception) -> None:
        if isinstance(error, AudioPermissionError):
            self._mic_state = MicrophoneState.PERMISSION_DENIED
            severity = EventSeverity.CRITICAL
        elif isinstance(error, AudioDisconnectedError):
            self._mic_state = MicrophoneState.DISCONNECTED
            severity = EventSeverity.ERROR
        else:
            self._mic_state = MicrophoneState.DISCONNECTED
            severity = EventSeverity.ERROR
        self.vad.reset()
        self._current_utterance_id = None
        self.event_bus.emit(
            "microphone_error",
            EventCategory.VOICE,
            severity=severity,
            payload={"mic_state": self._mic_state.value, "error": str(error)},
        )

    def trigger_emergency_stop(self, reason: str = "global_stop_shortcut") -> float:
        """Model-independent emergency stop returning local stop latency in ms."""
        onset_ns = self._clock_ns()
        self.state.set_stopped(True)
        cancelled, purged = self.state.cancel_all(reason)
        if cancelled:
            self.metrics.inc("cancellations", cancelled)
        if purged:
            self.metrics.inc("stale_proposals_rejected", len(purged))
        self.state_machine.stop(
            reason,
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
        )
        from reflex.runtime.scheduler import EventPriority

        self.scheduler.submit(
            EventPriority.STOP,
            "stop",
            intent_revision=self.state.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"reason": reason},
            event_monotonic_ns=onset_ns,
        )
        if self._emergency_stop_callback is not None:
            self._emergency_stop_callback(reason)
        done_ns = self._clock_ns()
        latency_ms = max(0.0, (done_ns - onset_ns) / 1_000_000.0)
        self.metrics.record_latency("speech_onset_to_pause_ms", latency_ms)
        self.event_bus.emit(
            "emergency_stop",
            EventCategory.SYSTEM,
            severity=EventSeverity.WARNING,
            payload={"reason": reason, "latency_ms": round(latency_ms, 3)},
        )
        return latency_ms

    def _interrupt_active_work(self, onset_ns: int, reason: str = "speech_onset") -> float:
        """Immediately pause new actions and invalidate pending proposals on speech onset."""
        measure_start_ns = self._clock_ns()
        self.state.set_paused(True)
        rev, purged, cancelled = self.state.bump_intent(
            source=IntentSource.SYSTEM_INTERRUPT,
            text=reason,
            is_final=False,
            created_ns=onset_ns,
            cancel_reason=reason,
        )
        if cancelled:
            self.metrics.inc("cancellations", cancelled)
        if purged:
            self.metrics.inc("stale_proposals_rejected", len(purged))
        self.metrics.inc("interruptions")
        from reflex.runtime.scheduler import EventPriority

        self.scheduler.submit(
            EventPriority.INTERRUPT,
            reason,
            intent_revision=rev.intent_revision,
            screen_revision=self.state.screen_revision,
            event_monotonic_ns=onset_ns,
        )
        if self.state_machine.state not in (AgentState.STOPPED, AgentState.LISTENING):
            self.state_machine.pause(
                reason,
                intent_revision=rev.intent_revision,
                screen_revision=self.state.screen_revision,
            )
        pause_done_ns = self._clock_ns()
        latency_ms = max(0.0, (pause_done_ns - measure_start_ns) / 1_000_000.0)
        self.metrics.record_latency("speech_onset_to_pause_ms", latency_ms)
        self.event_bus.emit(
            "voice_interruption",
            EventCategory.VOICE,
            severity=EventSeverity.WARNING,
            intent_revision=rev.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={
                "reason": reason,
                "cancelled": cancelled,
                "purged": len(purged),
                "onset_to_pause_ms": round(latency_ms, 3),
            },
        )
        return latency_ms

    def process_audio_chunk(self, chunk: AudioChunk) -> Optional[IntentRevision]:
        """Feed one streaming PCM16 chunk through VAD -> immediate interrupt -> STT."""
        if self._muted or self._mic_state in (
            MicrophoneState.MUTED,
            MicrophoneState.PERMISSION_DENIED,
        ):
            return None
        if self._mic_state == MicrophoneState.DISCONNECTED:
            self._mic_state = MicrophoneState.IDLE

        vad_event = self.vad.process(chunk)

        if vad_event == "speech_start":
            self._current_utterance_id = f"utt-{uuid.uuid4().hex[:8]}"
            self._utterance_start_ns = chunk.monotonic_ns
            self._last_partial_text = ""
            self._speech_end_ns = None
            self._mic_state = MicrophoneState.LISTENING
            # CRITICAL: Interrupt BEFORE calling STT so pending actions pause immediately.
            self._interrupt_active_work(chunk.monotonic_ns, reason="speech_onset")
            if self.state_machine.can_transition(AgentState.LISTENING):
                self.state_machine.transition(
                    AgentState.LISTENING,
                    "listening_to_user",
                    intent_revision=self.state.intent_revision,
                    screen_revision=self.state.screen_revision,
                )
            self.stt.reset()
            self._handle_stt_segment(
                self.stt.accept_audio(chunk, self._current_utterance_id, self._utterance_start_ns)
            )
            return None

        if vad_event == "speech_continue" and self._current_utterance_id is not None:
            seg = self.stt.accept_audio(
                chunk, self._current_utterance_id, self._utterance_start_ns
            )
            return self._handle_stt_segment(seg)

        if vad_event == "speech_end" and self._current_utterance_id is not None:
            self._speech_end_ns = chunk.monotonic_ns
            utt_id = self._current_utterance_id
            start_ns = self._utterance_start_ns
            final_seg = self.stt.finalize(utt_id, start_ns, chunk.monotonic_ns)
            self._current_utterance_id = None
            self._mic_state = MicrophoneState.IDLE
            if final_seg is None or not self._is_actionable(final_seg.text):
                # Do NOT blindly resume after noise/silence/empty utterance.
                self.state.set_paused(True)
                if self.state_machine.state not in (AgentState.PAUSED, AgentState.STOPPED):
                    self.state_machine.pause(
                        "non_actionable_speech_end",
                        intent_revision=self.state.intent_revision,
                        screen_revision=self.state.screen_revision,
                    )
                self.event_bus.emit(
                    "speech_end_no_intent",
                    EventCategory.VOICE,
                    payload={"resume_policy": self.config.resume_policy},
                )
                return None
            return self._commit_final_transcript(final_seg)

        return None

    def _is_actionable(self, text: str) -> bool:
        cleaned = text.strip().lower().strip(".,!?…")
        if len(cleaned) < self.config.min_actionable_chars:
            return False
        return cleaned not in _NOISE_PHRASES

    def _handle_stt_segment(self, segment: Optional[TranscriptSegment]) -> Optional[IntentRevision]:
        if segment is None:
            return None
        if segment.kind == TranscriptKind.PARTIAL:
            now_ns = segment.end_monotonic_ns
            if segment.text == self._last_partial_text:
                return None
            debounce_ns = self.config.partial_debounce_ms * 1_000_000.0
            if (now_ns - self._last_partial_emit_ns) < debounce_ns and self._last_partial_text:
                return None
            self._last_partial_text = segment.text
            self._last_partial_emit_ns = now_ns
            self.state.set_partial_transcript(segment)
            self.event_bus.emit(
                "transcript_partial",
                EventCategory.VOICE,
                intent_revision=self.state.intent_revision,
                payload={"utterance_id": segment.utterance_id, "text": segment.text},
            )
            return None
        # Final segment emitted mid-stream: commit immediately.
        self._current_utterance_id = None
        self._mic_state = MicrophoneState.IDLE
        if not self._is_actionable(segment.text):
            return None
        return self._commit_final_transcript(segment)

    def _commit_final_transcript(self, segment: TranscriptSegment) -> IntentRevision:
        final_ns = self._clock_ns()
        if self._speech_end_ns is not None and final_ns >= self._speech_end_ns:
            stt_ms = (final_ns - self._speech_end_ns) / 1_000_000.0
            self.metrics.record_latency("speech_end_to_final_ms", stt_ms)
            self._speech_end_ns = None
        return self._commit_intent(
            source=IntentSource.VOICE,
            text=segment.text.strip(),
            utterance_id=segment.utterance_id,
            created_ns=final_ns,
        )

    def submit_typed_command(self, text: str) -> Optional[IntentRevision]:
        """Typed command fallback routed through the exact same intent & invalidation pipeline."""
        cleaned = text.strip()
        if not cleaned:
            return None
        return self._commit_intent(
            source=IntentSource.TYPED,
            text=cleaned,
            utterance_id=f"typed-{uuid.uuid4().hex[:8]}",
            created_ns=self._clock_ns(),
        )

    def _commit_intent(
        self,
        *,
        source: IntentSource,
        text: str,
        utterance_id: str,
        created_ns: int,
    ) -> IntentRevision:
        rev, purged, cancelled = self.state.bump_intent(
            source=source,
            text=text,
            is_final=True,
            utterance_id=utterance_id,
            created_ns=created_ns,
            cancel_reason="new_instruction_committed",
        )
        if cancelled:
            self.metrics.inc("cancellations", cancelled)
        if purged:
            self.metrics.inc("stale_proposals_rejected", len(purged))
        self.state.set_paused(False)
        if self.state_machine.state != AgentState.STOPPED and self.state_machine.can_transition(
            AgentState.PLANNING
        ):
            self.state_machine.transition(
                AgentState.PLANNING,
                "intent_finalized",
                intent_revision=rev.intent_revision,
                screen_revision=self.state.screen_revision,
            )
        from reflex.runtime.scheduler import EventPriority

        self.scheduler.submit(
            EventPriority.USER_INTENT,
            "final_intent",
            intent_revision=rev.intent_revision,
            screen_revision=self.state.screen_revision,
            payload=rev,
            event_monotonic_ns=created_ns,
        )
        self.event_bus.emit(
            "transcript_final",
            EventCategory.VOICE,
            intent_revision=rev.intent_revision,
            screen_revision=self.state.screen_revision,
            payload={"source": source.value, "text": text, "utterance_id": utterance_id},
        )
        return rev
