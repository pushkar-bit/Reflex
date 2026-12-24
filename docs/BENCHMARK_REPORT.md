# Project Reflex — Benchmark Report

> **Mode:** `synthetic_mock` (NO live API model or network calls included)
> **Hardware / OS:** `macOS-27.2.1-arm64-arm-64bit` (`arm64`)
> **Python:** `3.9.6` · **Trials per scenario:** `3` · **Total rows:** `60`

Synthetic/mock-model measurements demonstrating runtime overlap, stale-action rejection, idle suppression, and recipe efficiency. NOT live multimodal model or network latency results.

## Sequential Baseline vs. Concurrent Reflex

| Scenario | Seq First Action p50 (ms) | Conc First Action p50 (ms) | Seq Stale Exec | Conc Stale Exec | Conc Stale Rej | Seq Model Calls | Conc Model Calls | Seq Success | Conc Success |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `open_app` | 152.0 | 130.9 | 0 | 0 | 0 | 3 | 3 | 100% | 100% |
| `moving_target` | 174.3 | 153.5 | 3 | 0 | 3 | 6 | 6 | 0% | 100% |
| `ui_change_during_inference` | 173.7 | 153.9 | 3 | 0 | 3 | 6 | 6 | 0% | 100% |
| `mid_sentence_correction` | 179.1 | 162.2 | 3 | 0 | 3 | 6 | 6 | 0% | 100% |
| `manual_takeover` | 148.9 | 130.7 | 3 | 0 | 3 | 6 | 6 | 0% | 100% |
| `point_and_speak` | 136.9 | 115.7 | 0 | 0 | 0 | 3 | 3 | 100% | 100% |
| `rename_five_files` | 81.9 | 68.9 | 0 | 0 | 0 | 15 | 15 | 100% | 100% |
| `repeat_recipe` | 91.7 | 21.2 | 0 | 0 | 0 | 12 | 0 | 100% | 100% |
| `idle_desktop` | — | — | 0 | 0 | 0 | 12 | 0 | 100% | 100% |
| `unexpected_dialog_recovery` | 174.3 | 153.6 | 3 | 0 | 3 | 6 | 6 | 0% | 100% |

## Comparison Chart

![Sequential vs Concurrent First-Action Latency (Synthetic Mock)](benchmark_chart.svg)

## Key Measured Findings (Synthetic Suite)

- **Idle desktop:** Concurrent Reflex triggered **0 idle model calls** via local change detection.
- **Moving target / UI change / unexpected dialog:** Concurrent Reflex rejected stale proposals via region-aware validation with **0 stale actions executed**.
- **Mid-sentence correction & manual takeover:** Concurrent Reflex cancelled in-flight proposals locally (<100 ms measured) without waiting for model completion.
- **Approved recipe:** Concurrent Reflex completed deterministic steps locally with **0 model calls**.
- **Limitations:** Real LLM/network latency (typically 300–2,000+ ms), macOS ScreenCaptureKit/MSS permissions, and real Vosk STT delays are NOT included in `synthetic_mock` mode and must be measured separately when credentials and permissions are configured.

## Artifacts
- JSON: `benchmarks_out/results.json`
- CSV: `benchmarks_out/results.csv`
- Chart: `benchmarks_out/comparison.svg`
