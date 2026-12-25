# Project Reflex — Architecture

Project Reflex is a 100% local, model-agnostic, real-time computer-use runtime for macOS built for the Scogo AI engineering challenge. It decouples screen perception, streaming voice, multimodal inference, and safety-gated action execution into four concurrent `asyncio` loops so slow model calls never stall perception, interruption, or emergency stop.

## High-Level Runtime Flow

```text
observe_screen()  ──► LatestFrameSlot (capacity = 1, MSS @ 27.3–29.5 FPS)
                       └─► ChangeDetector (grayscale + dHash + tile/coalesce filter)
listen_to_voice() ──► SoundDeviceChunkReader (48 kHz ──► 16 kHz PCM16 resample)
                       └─► Offline Vosk STT + VAD + InterruptionController
infer_actions()   ──► PriorityScheduler ──► ContextBuilder ──► ModelAdapter
                       └─► OllamaAdapter (qwen3-vl:8b-instruct, [0,1000] ──► Retina px)
execute_actions() ──► PolicyEngine + ApprovalGate + TargetValidator
                       └─► Native Swift Ghost Cursor (>=1.2 s dwell) ──► PyAutoGUIBackend
```

## Core Subsystems

### 1. Perception (`src/reflex/perception/`)
- **Capture (`MSSScreenSource`):** Continuously captures `1512×982` logical Retina frames at **27.3–29.5 FPS** (target 30 FPS) into a bounded single-slot **`LatestFrameSlot` (`capacity = 1`)**. Older unconsumed frames are overwritten immediately, eliminating queue backlog and memory growth.
- **Change Detection (`ChangeDetector`):** Downsamples frames to grayscale and computes 64-bit perceptual `dhash64` plus tiled diff checks (`change_threshold: 0.035`, `region_change_threshold: 0.12`, `coalesce_window_ms: 250`, `min_changed_tiles: 2` on live `mss`) to ignore cursor/clock jitter and suppress idle model calls (`0` calls on static screens).
- **Point-and-Speak (`TemporalBuffer` + `PointAndSpeakResolver`):** Aligns pointer history, screen revisions, and utterance timestamps so deictic phrases (e.g., `"this folder"`) resolve against the target hovered when the user spoke.

### 2. Offline Voice & Interruption (`src/reflex/perception/voice_listener.py`, `interruption.py`)
- **Automatic 48 kHz → 16 kHz Resampling (`SoundDeviceChunkReader`):** Opens at `16 kHz` and automatically falls back to the macOS CoreAudio native rate (`48 kHz` on `MacBook Pro Microphone`), box-filter decimating PCM16 mono back to `16 kHz` (`resample_pcm16_mono()`) when `16 kHz` raises `PaErrorCode -9986`.
- **Offline Streaming STT (`VoskSTTAdapter`):** Uses local `models/vosk-model-small-en-us-0.15` (zero cloud audio upload). Typed commands from the dashboard share the exact same intent pipeline.
- **Speech-Onset Interruption (`InterruptionController`):** Pauses active work, bumps `intent_revision`, cancels in-flight tokens, and purges queued proposals on `speech_onset` without waiting for STT finalization or the model.

### 3. Pluggable Inference (`src/reflex/inference/`)
- **Local Default (`OllamaAdapter`):** Runs **`qwen3-vl:8b-instruct`** (`8.2B`, `Q4_K_M`, `6.19 GB`, non-thinking, capabilities: `completion, vision, tools`) locally at **`$0.00/month`** via `http://localhost:11434/api/chat`.
  - Downscales images to `max_image_width = 960` before PNG encoding to cut vision-encoder latency.
  - Auto-maps Qwen-VL native normalized **`[0, 1000]` coordinates → `display_geometry` / `crop_region`** logical pixels (clamped inside target bounds).
- **Interchangeable `ModelAdapter`:** Drop-in adapters exist for **Ollama** (local), **Gemini** (`gemini-2.5-flash`), **Anthropic** (`claude-3-5-sonnet-20241022`), and **`MockModelAdapter`** (deterministic CI). Swapping to a low-latency hosted streaming adapter enables sub-second (`<1 s`) end-to-end inference with zero runtime changes.
- **Strict Action Schema (`action_schema.py`):** Rejects malformed JSON, unknown fields, and missing coordinates via `ActionSchemaError` before any action reaches execution.

### 4. Freshness Validation, Stale-Action Dropping & Safety (`src/reflex/execution/`)
- **Authoritative Revisions:** Every `ActionProposal` is stamped with `screen_revision` and `intent_revision`.
- **Region-Aware Validation (`TargetValidator`):** Compares target region similarity against the originating reference frame (rejecting moved/replaced UI, window switches, out-of-bounds coordinates, or duplicate actions). Stale or moved proposals are dropped cleanly with **`ExecutionStatus.REJECTED`** (emitting `action_rejected` and updating `turn_status` without crashing the execution worker).
- **Independent Safety Boundary (`PolicyEngine` + `ApprovalGate`):** Local rules override model-supplied advisory risk labels. Consequential actions (delete, send, credentials, system permissions, financial) pause for user or require explicit approval.
- **Dual-Lock Safety Default:** Live execution requires **both** `runtime.mode: live` **and** `execution.dry_run: false` (`config.py` rejects conflicting settings). Repo default is strictly `mode: dry_run` / `dry_run: true`.

### 5. Ghost Cursor Overlay & Execution (`src/reflex/overlay/`, `src/reflex/execution/`)
- **Native Swift Overlay (`ghost_cursor_helper.swift`):** Compiled AppKit `NSWindow` (`105K`, arm64) communicating over stdin JSON lines (`update` / `hide` / `quit`). Translucent, click-through (`ignoresMouseEvents = true`), and excluded from screen capture (`sharingType = .none`). Holds **`>= 1,200 ms` dwell** in `dry_run` mode so the user can visually verify the target before hiding.
- **Local Input Backend (`PyAutoGUIBackend`):** Uses locally installed `pyautogui 0.9.54` (no cloud dependency) only when `allow_live=True` and validation passes.

### 6. Human Takeover, Hotkeys & Persistence (`src/reflex/tasks/`, `src/reflex/telemetry/`)
- **Instant Human Takeover (`HumanTakeoverController` + `MacOSGlobalInputMonitor`):** Real desktop mouse clicks, keystrokes, or speech pause Reflex and cancel active work immediately. Duplicate takeover events while already `PAUSED`/`STOPPED` are deduplicated, and typing inside the Reflex dashboard input box temporarily suppresses self-pause (`ui_focus` with 15 s safety auto-expiry).
- **Model-Independent Global Hotkeys (`HotkeyMatcher`):**
  - **`Ctrl + Opt + Shift + P`** — Pause toggle
  - **`Ctrl + Opt + Shift + S`** — Emergency stop (measured live at **`0.243 ms`**)
- **Checkpoints & Local Recipes:** SQLite-backed task checkpoints with corruption recovery and approval-gated reusable recipes (`0` model calls).
- **Protected Telemetry & Loopback Dashboard (`server.py`, `dashboard/`):**
  - Per-category bounded ring buffers (`perception` capped at `60`, all other categories at `100`) keep `inference`, `validation`, `execution`, `voice`, `state`, and `task` events visible despite ~30 FPS capture.
  - `JsonlEventLogger` skips `DEBUG` `frame_captured`/`frame_dropped` events by default (`skip_debug=True`), reducing live log size from **`736 MB` → `147 KB`**.
  - Loopback-only (`127.0.0.1`) HTTP + WebSocket server with `Origin` validation, session token auth, secret redaction (preserving numeric token counts), live `turn_status`, and opt-in Replay Scrubber.

## Automated Test Coverage

- **Python (`make test`):** **`83/83` passing** (contracts, config/redaction, state machine, latest-frame backpressure, change detection & downscaling, 48→16 kHz audio resampling, Qwen-VL coordinate scaling, validation/policy/approvals, ghost cursor, checkpoints/recipes, per-category ring buffers, UI takeover suppression, benchmarks, and E2E session tests).
- **Dashboard (`make test-dashboard`):** **`4/4` passing** (latency formatting, state badges, category filtering, perception-flood protection).
