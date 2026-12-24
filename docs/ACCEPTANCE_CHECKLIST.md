# Project Reflex — Acceptance Checklist & PRD Requirement Matrix

**Source PRD:** [`docs/PRD.md`](PRD.md) (copied from `prd.txt`)  
**Last updated:** 2026-12-23  
**Legend:** `PASS` | `PARTIAL` | `FAIL` | `MISSING` | `UNVERIFIED` | `BLOCKED`

> Distinguishes automated/simulated verification (`PASS (sim/mock)`) from items blocked on external credentials, local speech weights, or macOS permissions (`BLOCKED`).

---

## 1. Phase 1 Foundation (`P1-*`) & State Machine (`SM-*`)

| ID | Requirement | Phase | Status | Evidence |
|---|---|---|---|---|
| P1-01 | `docs/PRD.md` byte-identical copy of `prd.txt` | 1 | **PASS** | `test_docs_exist_and_prd_preserved` |
| P1-02 | PRD requirement matrix | 1 | **PASS** | This document |
| P1-03 | `docs/ARCHITECTURE.md` | 1 | **PASS** | `docs/ARCHITECTURE.md` |
| P1-04 | `docs/IMPLEMENTATION_STATUS.md` & checklist | 1 | **PASS** | Updated through Phase 10 |
| P1-05 | Modular repository layout (no monolith) | 1 | **PASS** | `test_modular_packages_and_no_monolith` |
| P1-06 | `pyproject.toml`, `.env.example`, `.gitignore`, `config/*.yaml`, `Makefile` | 1 | **PASS** | `test_config.py`, `test_repo_structure.py` |
| P1-07 | Typed shared contracts & config loader | 1 | **PASS** | `test_contracts.py`, `test_config.py` |
| P1-08 | 12-state core state machine | 1 | **PASS** | `test_state_machine.py` |
| P1-09 | Phase 1 test suite executed & passing | 1 | **PASS** | `make test` (`72/72` total) |
| SM-01 | All 12 states defined | 1 | **PASS** | `test_all_twelve_states_exist` |
| SM-02 | Universal `PAUSED` / `STOPPED` + illegal transition rejection | 1 | **PASS** | `test_state_machine.py` |
| SM-03 | State transitions emit typed telemetry events | 1–2 | **PASS** | `test_event_bus_emits_state_transitions_and_jsonl_redacts_secrets` |

---

## 2. Functional Requirements (`FR-*`)

| ID | Requirement | Phase | Status | Evidence / Remaining External Dependency |
|---|---|---|---|---|
| FR-01 | Continuous screen perception (30 FPS, monotonic, change detect, latest slot) | 2 | **PASS (fake/sim)** / **BLOCKED (live MSS)** | `test_phase2_runtime.py`, `make observe`; live MSS requires `mss` + Screen Recording perm |
| FR-02 | Backpressure, latest-frame-wins, bounded queues, priority scheduler, cancel | 2 | **PASS** | `test_phase2_runtime.py` |
| FR-03 | Streaming voice, VAD, immediate pause, mid-sentence correction, typed fallback | 3 | **PASS (mock STT)** / **BLOCKED (live Vosk)** | `test_phase3_voice.py`; live mic requires `sounddevice`+`vosk`+model+mic perm |
| FR-04 | Model-agnostic `ModelAdapter`, streaming buffer, caching, usage/cost, Anthropic adapter | 4 | **PASS (mock + payload)** / **BLOCKED (live API key)** | `test_phase4_inference.py`; live API needs `ANTHROPIC_API_KEY` |
| FR-05 | Structured action execution (`click`, `double_click`, `type`, `scroll`, `keypress`, `hotkey`, `wait`, `stop`) | 5 | **PASS (fixture/dry-run)** / **BLOCKED (live OS input)** | `test_phase5_execution.py`; live requires `allow_live=True` + Accessibility perm |
| FR-06 | Stale-action prevention & region-aware freshness validation | 5 | **PASS** | `test_phase5_execution.py` (`TARGET_MOVED`, `WINDOW_CHANGED`, `OUT_OF_BOUNDS`, dup) |
| FR-07 | Ghost cursor translucent click-through overlay excluded from capture | 6 | **PASS (compiled + unit)** / **UNVERIFIED (manual visual)** | `build/ghost_cursor_helper` compiled (`105K`); `test_phase6_overlay.py` |
| FR-08 | Point-and-speak temporal ring buffer, multi-monitor scaling, disambiguation | 6 | **PASS** | `test_phase6_overlay.py` |
| FR-09 | Human takeover, immediate yield, approval invalidation, fresh re-observe resume | 7 | **PASS** | `test_phase7_tasks.py` |
| FR-10 | Task checkpointing in SQLite w/ migrations & corruption recovery | 7 | **PASS** | `test_phase7_tasks.py` (`test_corrupt_sqlite_recovery`) |
| FR-11 | Reusable approved local recipes w/ 0 model calls & permission enforcement | 7 | **PASS** | `test_phase7_tasks.py` |
| FR-12 | Action history with honest reversibility/undo labels & secret redaction | 7–8 | **PASS** | `test_phase7_tasks.py` |
| FR-13 | Opt-in replay recording (raw media stripped by default) & deletion | 8 | **PASS** | `test_phase8_server.py` |
| FR-14 | Live React + TS dashboard over secured loopback WebSocket | 8 | **PASS** | `dashboard/dist/` built (`250ms`), `tsc --noEmit` OK, `test_phase8_server.py`, `reflex serve` smoke test |

---

## 3. Latency, Cost, Benchmark, Security & UX (`LAT-*`, `COST-*`, `BM-*`, `SEC-*`, `UX-*`)

| ID | Requirement | Status | Evidence |
|---|---|---|---|
| LAT-01 | 30 FPS capture target | **PASS (fake)** | `test_30fps_capture_with_slow_2fps_model_keeps_latest_frame_and_bounded_memory` |
| LAT-02 | `<1,000 ms` first correct action (simple task) | **PASS (synthetic_mock)** / **BLOCKED (live)** | `open_app` p50 = `134.6 ms` synthetic; live model latency unmeasured |
| LAT-03 | Speech-end-to-final & speech-end-to-action separated | **PASS** | `MetricsCollector` + `TrialResult` fields |
| LAT-04 | `<100 ms` local interruption response | **PASS** | Verified in `test_phase3_voice.py` and `docs/BENCHMARK_REPORT.md` |
| LAT-05 | `<100 ms` local target validation | **PASS** | `test_clock_change_does_not_invalidate_unchanged_target` |
| LAT-06 | Pending inference frames = 1 | **PASS** | `LatestFrameSlot` capacity = 1 |
| LAT-07 | `0` idle inference calls | **PASS** | `test_idle_screen_triggers_zero_model_calls` + benchmark |
| LAT-08 | `0` stale actions executed in controlled tests | **PASS** | `test_phase5_execution.py` + `docs/BENCHMARK_REPORT.md` |
| COST-01..06 | Local-first, selective invocation, crops, caching, cancelled usage, budgets | **PASS** | `test_phase2_runtime.py`, `test_phase4_inference.py`, `test_phase7_tasks.py` |
| BM-01..04 | Sequential vs Concurrent, 10 PRD scenarios, CSV/JSON/MD, mode separation | **PASS (synthetic_mock)** | `docs/BENCHMARK_REPORT.md`, `benchmarks_out/results.{json,csv}` |
| SEC-01..08 | Authoritative policy, approval/pause/deny rules, prompt-injection notice, secret redaction | **PASS** | `test_phase4_inference.py`, `test_phase5_execution.py`, `test_config.py` |
| SEC-09 | No raw screenshots/audio retained by default | **PASS** | `config/settings.yaml`, `test_phase8_server.py` |
| SEC-10 | Explicit OS permission error handling | **PASS (error paths)** / **BLOCKED (live grants)** | `CapturePermissionError`, `AudioPermissionError`, `docs/SETUP_MACOS.md` |
| SEC-11 | Loopback bind, Origin check (`403`), session token (`401`) | **PASS** | `test_phase8_server.py` |
| SEC-12 | Real desktop execution gated behind explicit activation | **PASS** | `PyAutoGUIBackend(allow_live=False)` raises `PermissionError` |
| UX-01..05 | Visible state, manual yield, model-independent stop, concise labels, ambiguity clarification | **PASS** | Phases 3, 6, 7, 8 tests + dashboard |
