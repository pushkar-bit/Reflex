# Project Reflex

Model-agnostic, real-time concurrent computer-use AI runtime for macOS.

> **Current Phase:** Prompt 1 — Repository, PRD mapping, architecture, typed shared contracts, configuration, and core state machine.  
> See [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md) and [`docs/ACCEPTANCE_CHECKLIST.md`](docs/ACCEPTANCE_CHECKLIST.md) for audited status.

## Documentation

- [`docs/PRD.md`](docs/PRD.md) — Full product requirements document (from `prd.txt`)
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — Data flow, concurrency model, cancellation, state machine, trust boundaries
- [`docs/ACCEPTANCE_CHECKLIST.md`](docs/ACCEPTANCE_CHECKLIST.md) — Complete requirement matrix (`FR-*`, `SM-*`, `LAT-*`, `COST-*`, `BM-*`, `SEC-*`, `UX-*`)
- [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md) — Phase-start and exit-gate audit records

## Repository Layout

- `src/reflex/contracts/` — Typed shared contracts (monotonic time, frames, intent revisions, action proposals, checkpoints, recipes, telemetry, metrics, policy)
- `src/reflex/runtime/` — Core 12-state machine (`state_machine.py`); concurrent scheduler & event bus (Phase 2)
- `src/reflex/perception/` — Screen capture, change detection, voice/STT, pointer tracking (Phases 2, 3, 6)
- `src/reflex/inference/` — Model-agnostic `ModelAdapter`, context builder, structured output (Phase 4)
- `src/reflex/execution/` — Policy engine, target validator, serialized executor, outcome verifier (Phase 5)
- `src/reflex/tasks/` — SQLite task checkpoints, takeover, reusable recipes (Phase 7)
- `src/reflex/overlay/` — Ghost cursor & native macOS overlay (Phase 6)
- `src/reflex/telemetry/` — Structured JSONL logging, metrics, loopback WebSocket API (Phases 2, 8)
- `src/reflex/benchmarks/` — Sequential baseline vs concurrent runtime benchmark suite (Phase 9)
- `dashboard/` — React + TypeScript live dashboard (Phase 8)
- `config/` — `settings.yaml` and `action_policy.yaml` (non-secret defaults)
- `tests/` — Automated unit and integration tests

## Quickstart

```bash
# Copy template and paste your Gemini API key into .env (never commit .env)
cp .env.example .env
# Run live stack with Gemini (or pass --provider mock for offline dry-run)
make dev

# Run Phase 1–10 test suite (works with Python 3.9+ stdlib or pytest)
make test
make test-dashboard

# Run scripted fixture demo (correction, pointing, takeover, recipe)
make demo
```

## Safety Defaults

- Execution defaults to `dry_run: true` and `require_explicit_live_activation: true`.
- Raw screenshots and raw audio are **not** retained by default (`record_raw_screenshots: false`, `record_raw_audio: false`).
- Copy `.env.example` to `.env` for local overrides; never commit `.env` or credentials.
