# Project Reflex — Release Report (Final Wrap-Up)

**Date:** 2026-12-24  
**Environment:** `macOS-27.2.1-arm64` (Apple M3 Pro, `18 GB` RAM, `13.3 GiB` Metal GPU), Python `3.9.6`, Node.js `v20.18.0`, npm `10.8.2`, Ollama `0.40.25`, SQLite `3.54.0`

---

## 1. Executive Summary

All 10 build phases from `prompts.txt` are implemented, integrated end to end (`ReflexSession` + macOS OS hooks + live Vosk STT + native Swift ghost cursor + React/TypeScript dashboard + Vercel config), and verified with:

- **`78/78` Python tests PASS** (`make test`)
- **`3/3` dashboard Node tests PASS** (`make test-dashboard`)
- **Dashboard build PASS** (`tsc --noEmit && vite build` → `dashboard/dist/`) + `dashboard/vercel.json`
- **Native macOS Swift overlay compiled & smoke-tested** (`build/ghost_cursor_helper`, `105K`, arm64, `exit_code=0`)
- **Live macOS hardware verified:** `AXIsProcessTrusted: True`, `MacBook Pro Microphone`, `MSS capture OK: 1512 x 982`, **`28.59–29.75 FPS`** (`164,500` frames captured / `164,499` dropped — 1-frame slot), emergency stop **`0.513 ms`**
- **Local Ollama (`qwen3-vl:8b`, \$0/month) installed & verified live** in `http://localhost:11434/api/tags` (`8.2B`, `Q4_K_M`, `6.19 GB`, `vision/tools/thinking`)

---

## 2. Live `qwen3-vl:8b` Benchmark Findings (Honest Empirical Record)

| Check | Result | Notes |
|---|---|---|
| Single multimodal call (with `format: "json"`) | **`70,417.2 ms`** (`done_reason: stop`, `1,402` out tok) | Grammar constraint slowed thinking block |
| Single multimodal call (**without** `format: "json"`) | **`13,721.0 ms`** (`done_reason: stop`, `328` out tok) | **5.1× faster**; exact valid JSON returned |
| Metal decode throughput | **`25.15–25.99 tok/s`** | `1,605` cached prompt tokens (`47 ms/tok` incremental) |
| 3-trial `report.py --provider ollama --model qwen3-vl:8b --trials 3` | **`0/3` under `num_predict=2048`** (`~81.4 s`/trial, `done_reason: length`) | Thinking variant ignores `think: false` in Ollama `0.40.25`; exceeded 2,048 tokens inside `message.thinking` |
| Earlier Gemini key check | **`403 PERMISSION_DENIED`** | Free tier unavailable on that project (artifact deleted) |

**Engineering takeaways:**
- `OllamaAdapter` defaults to `json_mode=False` (relying on Reflex's strict `parse_action_json()` validator), `keep_alive="15m"`, `num_predict=2048`, and explicit empty-content diagnostics.
- For sub-second (`<1 s`) interactive desktop actuation, pair Reflex with a **non-thinking vision model** (e.g., `qwen2.5vl:3b` / `gemma3:4b`) or a fast cloud VLM (`GeminiAdapter` / `AnthropicMessagesAdapter`).

---

## 3. Synthetic 60-Trial Benchmark Summary (`synthetic_mock`)

See [`docs/BENCHMARK_REPORT.md`](BENCHMARK_REPORT.md) and [`docs/benchmark_chart.svg`](benchmark_chart.svg):
- `open_app` first action p50: `152.0 ms` (seq) → **`130.9 ms`** (conc) *(PRD prototype reference: `831.7 ms` → `711.7 ms`, ~14.4%)*
- `idle_desktop` model calls: `12` → **`0`**
- `repeat_recipe`: `91.7 ms` (`12` calls) → **`21.2 ms` (`0` calls)**
- Dynamic UI / moving target / mid-sentence correction / takeover / unexpected dialog: `3` stale executed (`0%` success) → **`0` stale executed (`100%` success)**

---

## 4. Safety, Deployment & Remaining Optional Steps

- **`dry_run: true`** remains active in `config/settings.yaml` — flip `mode: live` and `dry_run: false` only when ready for real OS clicks/typing.
- **Emergency stop:** **`Ctrl + Opt + Shift + S`** · **Pause toggle:** **`Ctrl + Opt + Shift + P`**
- **Vercel (`dashboard/`):** `dashboard/vercel.json` is committed and pushed (`Root Directory: dashboard`, `Vite`, `dist/`).
- **Remaining user-only actions:** Record the 6-scene demo video ([DEMO_SCRIPT.md](DEMO_SCRIPT.md)) and optionally switch to a non-thinking VLM or cloud key for sub-second live inference.
