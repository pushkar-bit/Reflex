# Project Reflex — Benchmarks

All measurements strictly separate **synthetic (`synthetic_mock`)** runtime benchmarks from **live macOS hardware (`live_model`)** observations on Apple M3 Pro (`macOS-27.2.1-arm64`, `18 GB` RAM, `Python 3.9.6`).

## Live macOS Hardware Results (`Ollama qwen3-vl:8b-instruct`, `$0.00/mo`)

| Metric | Measured Result | Notes |
|---|---:|---|
| **Screen Capture (`MSSScreenSource`)** | **`27.3–29.5 FPS`** | `1512×982` Retina capture into `LatestFrameSlot` (`capacity = 1`) |
| **Warm Local Inference (`qwen3-vl:8b-instruct`)** | **`~3.5–3.8 s`** (`3,724 ms` observed) | Non-thinking 8.2B `Q4_K_M`, `max_image_width=960`, `47` output tok |
| **Cold Local Inference (model load + frame)** | **`~9.6 s`** (`9,653 ms` observed) | First request after startup loading `6.19 GB` into Metal VRAM |
| **Previous Thinking Model (`qwen3-vl:8b`)** | **`~90 s` timeout** (`0/3` stress trials) | Ignored `think: false`; burned `1,479+` hidden reasoning tokens |
| **Monthly Model Cost** | **`$0.00 / month`** | 100% local Ollama + offline Vosk STT + local `pyautogui` |
| **Pointer Coordinate Accuracy (`OPEN DEMO`)** | **`2–5 px`** | Scaled `(497, 588)` `[0, 1000]` → `(751, 576)` vs. center `(756, 575)` |
| **Swift Ghost Cursor Dry-Run Dwell** | **`1,253 ms`** | Target `>= 1,200 ms` (`proposed` → `DRY RUN` → `hidden`) |
| **Global Emergency Stop (`Ctrl+Opt+Shift+S`)** | **`0.243 ms`** | Model-independent OS `CGEventTap` path (target `< 100 ms`) |
| **Speech-Onset Pause Latency** | **`0.025–0.128 ms`** | Local VAD interruption prior to STT finalization |
| **Live Telemetry Log Footprint** | **`736 MB → 147 KB`** | Skipping `DEBUG` `frame_captured`/`frame_dropped` in `JsonlEventLogger` |
| **Automated Test Suites** | **`83/83` Py · `4/4` UI** | `make test` + `make test-dashboard` passing |

## Sequential Baseline vs. Decoupled Concurrent Runtime

Synthetic/mock-model suite (`60` total rows, `3` trials per scenario, reproducible via `make benchmark`; full report in [docs/BENCHMARK_REPORT.md](docs/BENCHMARK_REPORT.md)):

| Scenario | Sequential Baseline | Decoupled Reflex | Outcome |
|---|---:|---:|---|
| **`open_app` (first action p50)** | `152.0 ms` | **`130.9 ms`** | `~13.9%` faster via pipeline overlap |
| **`point_and_speak` (first action p50)** | `136.9 ms` | **`115.7 ms`** | Temporal buffer resolves deictic target |
| **`rename_five_files` (p50)** | `81.9 ms` | **`68.9 ms`** | Checkpointed multi-step progression |
| **`repeat_recipe` (p50 / model calls)** | `91.7 ms` (`12` calls) | **`21.2 ms` (`0` calls)** | Deterministic local recipe fast-lane |
| **`idle_desktop` (model calls)** | `12` calls | **`0` calls** | Local change detection suppresses idle burn |
| **`moving_target` / `ui_change_during_inference`** | `3` stale exec (`0%` ok) | **`0` stale exec (`100%` ok)** | Rejected via `ExecutionStatus.REJECTED` |
| **`mid_sentence_correction` / `manual_takeover`** | `3` stale exec (`0%` ok) | **`0` stale exec (`100%` ok)** | Cancelled locally before execution |
| **`unexpected_dialog_recovery`** | `3` stale exec (`0%` ok) | **`0` stale exec (`100%` ok)** | Blocked stale action on dialog shift |

![Sequential vs Concurrent First-Action Latency](docs/benchmark_chart.svg)

## Reaching the `< 1 s` Target

Local 8B vision inference on an Apple M3 Pro (`~3.5–3.8 s` warm / `~9.6 s` cold) trades raw inference latency for **`$0.00/month` privacy and zero cloud API keys**. Because Reflex's runtime overhead (capture, change detection, validation, cancellation, and emergency stop) is already **sub-millisecond to low tens of milliseconds**, reaching the `< 1 s` end-to-end target requires only swapping the pluggable `ModelAdapter` (e.g., `GeminiAdapter`, `AnthropicMessagesAdapter`, or a faster streaming vision endpoint) — with **no architectural changes** to perception, voice interruption, validation, overlay, or safety policy.
