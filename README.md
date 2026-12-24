# Project Reflex

**A 100% local, model-agnostic, real-time computer-use runtime for macOS — built for the Scogo AI engineering challenge (\$0/month, no cloud API keys required).**

> Continuously observes the screen, listens to voice, interrupts mid-sentence, validates target freshness before acting, yields immediately to the human, and saves approved workflows as zero-call local recipes.

---

## Architecture — 4 Concurrent Async Loops

```text
observe_screen()  ──► Single latest-frame slot (MSS @ ~29 FPS, zero backlog)
listen_to_voice() ──► Offline Vosk streaming STT + local VAD + instant interruption
infer_actions()   ──► Interchangeable ModelAdapter (Ollama / Gemini / Anthropic / Mock)
execute_actions() ──► Local PolicyEngine + ApprovalGate + TargetValidator + SerializedExecutor
```

- **Local perception:** `MSSScreenSource` (`1512×982` live capture verified at **29.67 FPS**), downsampled grayscale + perceptual dHash change detection, coalescing window, and ignore regions.
- **Offline voice:** `VoskSTTAdapter` (`models/vosk-model-small-en-us-0.15`) + `SoundDeviceChunkReader` (`MacBook Pro Microphone`) + typed command fallback sharing the exact same intent pipeline.
- **Model-agnostic inference:** Swappable `ModelAdapter` supporting **local Ollama (`qwen3-vl:8b`, \$0/month)**, **Google Gemini (`gemini-2.5-flash`)**, **Anthropic (`claude-3-5-sonnet-20241022`)**, and a deterministic **`MockModelAdapter`** for CI/tests.

---

## How Reflex Solves the 4 Core Challenges

1. **Backpressure (30 FPS screen vs. slower model):** Single-slot `LatestFrameSlot` (`capacity = 1`) guarantees bounded memory with zero frame queue backlog. Verified live on macOS: **`10,273` frames captured / `10,272` dropped** (later sustained past **`164,500` frames captured / `164,499` dropped** at **28.59–29.75 FPS**).
2. **UI changes mid-inference:** Every proposal carries `screen_revision` and `intent_revision`. `TargetValidator` performs region-aware freshness checks (ignoring unrelated changes like clocks while rejecting moved/replaced targets, window switches, out-of-bounds coords, and duplicates).
3. **Mid-sentence corrections:** `InterruptionController` pauses actions, bumps `intent_revision`, cancels in-flight tokens, and purges queued proposals on **speech onset** — without waiting for STT finalization or the model. Live emergency stop measured at **`0.513 ms`** (target `<100 ms`).
4. **Idle credit burn:** Local change detection suppresses **100% of idle model calls** (`0` calls on static screens). Approved deterministic recipes execute locally with **`0` model calls**. Local Ollama runs at **\$0/month**.

---

## What Reflex Adds Beyond the Prompt

- **Native macOS Ghost Cursor Overlay** ([ghost_cursor_helper.swift](src/reflex/overlay/native/ghost_cursor_helper.swift)): Compiled AppKit `NSWindow` (`105K`, arm64) — translucent, click-through (`ignoresMouseEvents = true`), excluded from screen capture & `Cmd+Shift+4` (`sharingType = .none`).
- **Point-and-Speak Temporal Buffer** ([temporal_buffer.py](src/reflex/perception/temporal_buffer.py)): Aligns pointer history, screen revisions, and speech segments to resolve `"this folder"`, `"the second one"`, and flag ambiguity rather than guessing.
- **Human Takeover & Global Hardware Hotkeys** ([macos_hooks.py](src/reflex/perception/macos_hooks.py)): `MacOSGlobalInputMonitor` (`CGEventTap`), `MacOSAccessibilityReader` (`AXUIElement`), **`Ctrl+Opt+Shift+S`** emergency stop, and **`Ctrl+Opt+Shift+P`** pause toggle.
- **Persistent Task Checkpoints & Local Recipes** ([tasks/](src/reflex/tasks/)): SQLite-backed checkpoints (evidence-gated completion, migrations, corruption backup/recovery), goal reconciliation, and approval-gated reusable recipes (`0` model calls).
- **Independent Safety Boundary** ([execution/](src/reflex/execution/)): Local `PolicyEngine` + expiring `ApprovalGate` overriding advisory model risk labels (`dry_run: true` by default; `PyAutoGUIBackend` requires explicit `allow_live=True`).
- **React + Vite + TypeScript Dashboard** ([dashboard/](dashboard/)): Loopback WebSocket API (`127.0.0.1`, Origin check, session token auth), Vercel config (`dashboard/vercel.json`), live approvals, recipe CRUD/run, live settings editor, and opt-in **Replay Scrubber** (`GET /api/replay/<session_id>`).
- **Automated Tests & Benchmark Charts:** **`78/78` Python tests**, **`3/3` dashboard Node tests**, and reproducible JSON/CSV/SVG benchmarks ([docs/BENCHMARK_REPORT.md](docs/BENCHMARK_REPORT.md)).

---

## Benchmark Summary

| Benchmark / Mode | Sequential Baseline | Concurrent Reflex | Key Observation |
|---|---:|---:|---|
| **PRD Prototype Reference (synthetic)** | `831.7 ms` | `711.7 ms` | ~14.4% pipeline overlap speedup |
| **60-Trial Suite: `open_app` p50 (synthetic_mock)** | `152.0 ms` | **`130.9 ms`** | ~13.9% faster first correct action |
| **60-Trial Suite: Dynamic UI / Interrupts (synthetic_mock)** | `3` stale exec (`0%` ok) | **`0` stale exec (`100%` ok)** | Region-aware validation & cancel |
| **60-Trial Suite: `idle_desktop` model calls** | `12` calls | **`0` calls** | Local change detection |
| **60-Trial Suite: `repeat_recipe` p50 / calls** | `91.7 ms` (`12` calls) | **`21.2 ms` (`0` calls)** | Deterministic local fast-lane |
| **Live macOS Capture & Stop (M3 Pro, `mss` + `vosk`)** | — | **`28.6–29.8 FPS` / `0.513 ms` stop** | `164,500` frames, `1`-frame slot |
| **Live Local Ollama (`qwen3-vl:8b` 8.2B Q4_K_M, \$0/mo)** | — | **`13.7 s`** (`328` tok, no `format:json`) | `~25.5 tok/s` Metal; `5.1×` faster than `format:json` (`70.4 s`). *Thinking variant exceeded `num_predict=2048` on 3-trial stress run (`0/3` completed); use a non-thinking VLM for `<1 s` targets.* |

> Synthetic (`synthetic_mock`) and live (`live_model`) results are strictly separated. See [docs/BENCHMARK_REPORT.md](docs/BENCHMARK_REPORT.md) and [docs/benchmark_chart.svg](docs/benchmark_chart.svg).

---

## Quickstart (macOS — 100% Local, \$0/month)

```bash
# 1. Start local Ollama & pull the vision model (one-time)
open -a Ollama
/Applications/Ollama.app/Contents/Resources/ollama pull qwen3-vl:8b

# 2. Launch Reflex in safe dry-run mode (live MSS capture + Vosk STT + OS hooks + dashboard)
PYTHONPATH=src .venv/bin/python -m reflex.cli serve \
  --provider ollama --model qwen3-vl:8b --backend mss \
  --vosk-model models/vosk-model-small-en-us-0.15 \
  --enable-os-hooks --port 8766

# 3. Run automated verification
make test              # 78/78 Python tests
make test-dashboard    # 3/3 dashboard Node tests
make demo              # Scripted fixture demo (correction, pointing, takeover, recipe)
make benchmark         # Regenerate sequential vs concurrent CSV/JSON/SVG report
```

## Safety & Hotkeys

- **`dry_run: true`** by default — validates and logs actions without dispatching real OS clicks/keystrokes.
- **Emergency stop:** **`Ctrl + Opt + Shift + S`** *(model-independent)* · **Pause toggle:** **`Ctrl + Opt + Shift + P`**
- **Privacy:** Raw screenshots and audio are **not** retained by default (`record_raw_screenshots: false`, `record_raw_audio: false`). Secrets belong only in `.env` (gitignored).
- **Dashboard deployment (Vercel):** Set **Root Directory** to `dashboard` (uses [dashboard/vercel.json](dashboard/vercel.json) SPA rewrite). The Python desktop runtime always stays local on `127.0.0.1`.

## Documentation

- [`docs/PRD.md`](docs/PRD.md) · [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/BENCHMARK_REPORT.md`](docs/BENCHMARK_REPORT.md) · [`docs/RELEASE_REPORT.md`](docs/RELEASE_REPORT.md) · [`docs/SETUP_MACOS.md`](docs/SETUP_MACOS.md) · [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md)
