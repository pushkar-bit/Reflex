"""Phase 3 tests: streaming voice, mid-sentence corrections, silence, disconnect, emergency stop."""

from __future__ import annotations

import asyncio
import unittest

from reflex.contracts import ActionProposal, ActionType, IntentSource
from reflex.perception.interruption import InterruptionController, VoiceControllerConfig
from reflex.perception.screen_capture import FakeScreenSource
from reflex.perception.voice_listener import (
    AudioChunk,
    AudioDisconnectedError,
    AudioPermissionError,
    MicrophoneState,
    MockSTTAdapter,
    make_pcm16_tone,
    resample_pcm16_mono,
)
from reflex.runtime import (
    AgentState,
    CancellationTokenSource,
    ConcurrentRuntime,
    EventBus,
    EventPriority,
    PriorityScheduler,
    SharedRuntimeState,
    StateMachine,
)
from reflex.telemetry import MetricsCollector


def _make_harness(stt: MockSTTAdapter | None = None, config: VoiceControllerConfig | None = None):
    state = SharedRuntimeState()
    sm = StateMachine()
    sched = PriorityScheduler()
    bus = EventBus()
    metrics = MetricsCollector()
    sm.add_listener(bus.make_state_transition_handler())
    ctrl = InterruptionController(
        shared_state=state,
        state_machine=sm,
        scheduler=sched,
        event_bus=bus,
        metrics=metrics,
        stt_adapter=stt or MockSTTAdapter(),
        config=config or VoiceControllerConfig(speech_end_silence_ms=100.0, partial_debounce_ms=0.0),
    )
    return ctrl, state, sm, sched, bus, metrics


class TestVoiceAndInterruption(unittest.TestCase):
    def test_mid_sentence_correction_invalidates_obsolete_action_below_100ms(self) -> None:
        stt = MockSTTAdapter(
            [
                ("Open YouTube and search for", False),
                ("Open YouTube and search for cats", False),
                ("Actually open Spotify", False),
            ]
        )
        ctrl, state, sm, sched, _, metrics = _make_harness(stt=stt)

        # Simulate active task executing/planning
        first_rev = ctrl.submit_typed_command("Open YouTube")
        self.assertIsNotNone(first_rev)
        obsolete_cts = CancellationTokenSource("req-yt", intent_revision=first_rev.intent_revision)  # type: ignore[union-attr]
        state.register_token(obsolete_cts)
        state.action_channel.put(
            ActionProposal("p-yt", ActionType.CLICK, 1, first_rev.intent_revision, "YouTube", x=10, y=10)  # type: ignore[union-attr]
        )

        loud = make_pcm16_tone(30, amplitude=0.3)
        quiet = make_pcm16_tone(30, amplitude=0.001)

        # Speech onset interrupts immediately without waiting for STT finalization
        ctrl.process_audio_chunk(AudioChunk(loud, 16000, 1_000_000_000))
        self.assertTrue(obsolete_cts.is_cancelled)
        self.assertEqual(len(state.action_channel), 0)
        onset_latencies = metrics.snapshot()["latencies"]["speech_onset_to_pause_ms"]
        self.assertGreaterEqual(onset_latencies["count"], 1)
        self.assertLess(onset_latencies["p95"], 100.0)

        # Partial transcripts never authorize execution
        self.assertIsNone(ctrl.process_audio_chunk(AudioChunk(loud, 16000, 1_030_000_000)))
        self.assertIsNone(ctrl.process_audio_chunk(AudioChunk(loud, 16000, 1_060_000_000)))
        self.assertEqual(state.intent_revision, first_rev.intent_revision + 1)  # type: ignore[union-attr]

        # Silence past speech_end_silence_ms commits finalized corrected intent
        self.assertIsNone(ctrl.process_audio_chunk(AudioChunk(quiet, 16000, 1_100_000_000)))
        final_rev = ctrl.process_audio_chunk(AudioChunk(quiet, 16000, 1_250_000_000))
        self.assertIsNotNone(final_rev)
        self.assertEqual(final_rev.text, "Actually open Spotify")  # type: ignore[union-attr]
        self.assertTrue(final_rev.authorizes_execution)  # type: ignore[union-attr]
        self.assertEqual(sm.state, AgentState.PLANNING)
        self.assertIsNotNone(sched.pop_nowait())

    def test_resample_pcm16_mono_48k_to_16k(self) -> None:
        raw_48k = make_pcm16_tone(50, amplitude=0.3, sample_rate=48000)
        resampled = resample_pcm16_mono(raw_48k, 48000, 16000)
        # 50 ms at 16 kHz = 800 samples = 1600 bytes
        self.assertEqual(len(resampled), 1600)
        self.assertGreater(AudioChunk(resampled, 16000, 0).rms_energy(), 0.05)

    def test_noisy_or_empty_speech_does_not_blindly_resume(self) -> None:
        stt = MockSTTAdapter([("uh", False)])
        ctrl, state, sm, _, _, _ = _make_harness(stt=stt)
        ctrl.submit_typed_command("Rename files")
        loud = make_pcm16_tone(30, amplitude=0.3)
        quiet = make_pcm16_tone(30, amplitude=0.0)

        ctrl.process_audio_chunk(AudioChunk(loud, 16000, 1_000_000_000))
        ctrl.process_audio_chunk(AudioChunk(quiet, 16000, 1_050_000_000))
        result = ctrl.process_audio_chunk(AudioChunk(quiet, 16000, 1_200_000_000))
        self.assertIsNone(result)
        self.assertTrue(state.paused)
        self.assertEqual(sm.state, AgentState.PAUSED)

    def test_silence_alone_does_not_interrupt(self) -> None:
        ctrl, state, sm, _, _, metrics = _make_harness()
        ctrl.submit_typed_command("Keep going")
        quiet = make_pcm16_tone(30, amplitude=0.001)
        for i in range(5):
            ctrl.process_audio_chunk(AudioChunk(quiet, 16000, (i + 1) * 30_000_000))
        self.assertFalse(state.paused)
        self.assertEqual(metrics.snapshot()["counters"]["interruptions"], 0)
        self.assertEqual(sm.state, AgentState.PLANNING)

    def test_mute_disconnect_and_permission_denied(self) -> None:
        ctrl, state, _, _, _, _ = _make_harness()
        ctrl.set_muted(True)
        self.assertEqual(ctrl.mic_state, MicrophoneState.MUTED)
        loud = make_pcm16_tone(30, amplitude=0.4)
        ctrl.process_audio_chunk(AudioChunk(loud, 16000, 1_000_000_000))
        self.assertFalse(state.paused)

        ctrl.set_muted(False)
        self.assertEqual(ctrl.mic_state, MicrophoneState.IDLE)

        ctrl.handle_audio_error(AudioDisconnectedError("USB mic unplugged"))
        self.assertEqual(ctrl.mic_state, MicrophoneState.DISCONNECTED)

        ctrl.handle_audio_error(AudioPermissionError("Denied"))
        self.assertEqual(ctrl.mic_state, MicrophoneState.PERMISSION_DENIED)

    def test_repeated_interruptions_increment_revision_monotonically(self) -> None:
        stt = MockSTTAdapter([("first", False), ("second", False), ("third", False)])
        ctrl, state, _, _, _, metrics = _make_harness(stt=stt)
        loud = make_pcm16_tone(20, amplitude=0.3)
        quiet = make_pcm16_tone(20, amplitude=0.0)
        revs = []
        t = 1_000_000_000
        for _ in range(3):
            ctrl.process_audio_chunk(AudioChunk(loud, 16000, t))
            ctrl.process_audio_chunk(AudioChunk(quiet, 16000, t + 50_000_000))
            ctrl.process_audio_chunk(AudioChunk(quiet, 16000, t + 200_000_000))
            revs.append(state.intent_revision)
            t += 500_000_000
        self.assertEqual(revs, sorted(revs))
        self.assertEqual(len(set(revs)), 3)
        self.assertEqual(metrics.snapshot()["counters"]["interruptions"], 3)

    def test_emergency_stop_during_hung_inference_is_model_independent(self) -> None:
        source = FakeScreenSource(width=64, height=36)
        executed = []

        async def scenario() -> tuple[float, AgentState]:
            started = asyncio.Event()

            async def hung_infer(frame, intent, cts):  # type: ignore[no-untyped-def]
                started.set()
                await asyncio.sleep(5.0)
                return ActionProposal("late", ActionType.WAIT, 1, intent.intent_revision, "late")

            async def exec_cb(proposal):  # type: ignore[no-untyped-def]
                executed.append(proposal)

            rt = ConcurrentRuntime(
                screen_source=source,
                target_fps=20.0,
                observe_only=False,
                inference_cb=hung_infer,
                execution_cb=exec_cb,
            )
            ctrl = InterruptionController(
                shared_state=rt.state,
                state_machine=rt.state_machine,
                scheduler=rt.scheduler,
                event_bus=rt.event_bus,
                metrics=rt.metrics,
                stt_adapter=MockSTTAdapter(),
            )
            ctrl.bind_emergency_stop(rt.request_stop)
            ctrl.submit_typed_command("open browser")
            run_task = asyncio.create_task(rt.run(duration_seconds=3.0))
            await started.wait()
            stop_latency_ms = ctrl.trigger_emergency_stop("user_hotkey")
            await asyncio.wait_for(run_task, timeout=1.0)
            return stop_latency_ms, rt.state_machine.state

        latency_ms, final_state = asyncio.run(scenario())
        self.assertLess(latency_ms, 100.0)
        self.assertEqual(final_state, AgentState.STOPPED)
        self.assertEqual(executed, [])


if __name__ == "__main__":
    unittest.main()
