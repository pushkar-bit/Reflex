# Project Reflex — System Architecture

**Status:** Phase 1 baseline architecture  
**Companion docs:** [`docs/PRD.md`](PRD.md) · [`docs/ACCEPTANCE_CHECKLIST.md`](ACCEPTANCE_CHECKLIST.md) · [`docs/IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md)

---

## 1. Design Principles

1. **Concurrent, not sequential.** Observation, listening, inference, and execution run as independently managed `asyncio` tasks coordinated via versioned shared state and bounded channels. Blocking I/O or CV work runs in executors/threads so the event loop stays responsive.
2. **Latest-frame-wins backpressure.** Screen capture produces up to 30 FPS while multimodal models run far slower. A single latest-frame slot prevents unbounded queues and memory growth.
3. **Local-first, model-agnostic.** Change detection, deduplication, VAD, STT, pointer buffering, intent invalidation, freshness checks, policy enforcement, and recipe preconditions run locally. The multimodal model sits behind a replaceable `ModelAdapter` interface.
4. **Safety enforced locally.** Model risk labels and webpage/document contents are strictly untrusted/advisory. The local policy engine and pre-execution validator decide whether an action may execute.
5. **Monotonic timing.** Every latency measurement, frame timestamp, utterance span, and cancellation event uses `time.monotonic_ns()` (`monotonic_ms()` / `monotonic_ns()` helpers) to avoid wall-clock skew. Wall-clock ISO timestamps are recorded only for human-readable audit logs.
6. **Fail closed & explicit cancellation.** Any stale revision, pause, voice onset, manual takeover, timeout, or emergency stop invalidates pending proposals immediately—even if an upstream provider cannot cancel its HTTP stream.

---

## 2. High-Level Data Flow

```mermaid
flowchart TD
    subgraph Perception["Perception Layer (Local, Continuous)"]
        SC["Screen Capture Worker (30 FPS target, MSS / fake)"]
        CD["Change Detector (downsample + region diff)"]
        VL["Voice Listener & VAD (Sounddevice / typed fallback)"]
        STT["Streaming STT Adapter (Vosk / mock)"]
        PT["Pointer Tracker & Temporal Ring Buffer"]
    end

    subgraph Core["Concurrent Runtime Core"]
        SS["Versioned Shared State (latest_frame, screen_revision, intent_revision, checkpoint)"]
        SCH["Priority-Aware Scheduler (stop/interrupt > intent > visual change)"]
        EB["Bounded Event Bus (telemetry & dashboard broadcast)"]
        SM["Core State Machine (12 states)"]
    end

    subgraph Inference["Inference Layer (Replaceable)"]
        CB["Context Builder (image/crop, intent, checkpoint, schema, pointer ctx)"]
        MA["ModelAdapter (API provider / deterministic mock)"]
        AV["Strict Action Schema Validator"]
    end

    subgraph Safety["Safety & Execution Layer"]
        PE["Local Action Policy Engine (allow / approval / deny / pause)"]
        TV["Pre-Execution Target Validator (freshness, region, window, bounds)"]
        EX["Serialized Single Input Executor (PyAutoGUI / dry-run / fixture)"]
        OV["Outcome Verifier (re-observe & verify)"]
    end

    subgraph Persistence["Tasks, Overlay & Observability"]
        CP["Task Checkpoint Store (SQLite)"]
        RC["Recipe Engine (local approved workflows)"]
        GC["Ghost Cursor Overlay (macOS native helper / non-intercepting)"]
        TL["Telemetry Logger (JSONL, redacted) & Metrics"]
        UI["React + TS Dashboard (loopback WebSocket + token auth)"]
    end

    SC --> CD --> SS
    VL --> STT --> SS
    PT --> SS
    SS --> SCH
    SS --> SM
    SM --> EB
    SCH -->|"highest priority: stop / pause"| PE
    SCH -->|"latest frame + final intent"| CB --> MA --> AV
    AV --> PE
    PE -->|"allow"| TV
    PE -->|"require_approval"| SM
    TV -->|"valid"| EX --> OV --> CP
    TV -->|"stale / rejected"| SCH
    EX --> GC
    PE --> GC
    RC -->|"deterministic step"| TV
    RC -->|"mismatch"| SCH
    CP --> CB
    EB --> TL
    EB --> UI
```

---

## 3. Concurrency Model

The runtime schedules four primary asynchronous workers plus optional auxiliary workers:

```python
await asyncio.gather(
    observe_screen(),    # Producer -> single latest_frame slot + screen_revision
    listen_to_voice(),   # Producer -> transcript_partial/final + intent_revision + immediate pause
    infer_actions(),     # Consumer/Producer -> reads latest_frame, emits validated ActionProposal
    execute_actions(),   # Single serialized consumer -> validates freshness, policy, executes, verifies
)
```

### Bounded Channels & Memory Guarantees

| Channel / Structure | Capacity | Overflow / Backpressure Policy |
|---|---|---|
| `latest_frame` slot | **1** | Atomic replace (latest-frame-wins); increments `dropped_frames` telemetry counter |
| `intent_events` queue | Bounded (e.g., 32) | Priority insertion; stop/interrupt bypasses queue via direct cancellation signal |
| `action_channel` queue | Bounded (e.g., 8) | Old-revision items purged immediately on `intent_revision` bump |
| `pointer_history` ring buffer | Bounded by duration/count (e.g., 30 s / 600 samples) | Evicts oldest sample |
| `event_bus` subscriber queues | Bounded per subscriber (e.g., 256) | Drop non-critical visual/debug events; never drop stop/error/approval events |

### Executor Strategy

- Blocking screen capture (MSS), OpenCV/NumPy image comparisons, audio capture/Vosk inference, SQLite writes, and PyAutoGUI input calls run in dedicated thread executors or single-threaded worker queues—never directly on the `asyncio` event loop.
- Desktop input execution uses a **single serialized executor** to guarantee two actions never interleave OS mouse/keyboard input.

---

## 4. Revision Tracking & Cancellation Propagation

Two monotonically increasing revision counters prevent stale execution:

- **`screen_revision`** (`int`, starts at 0): Incremented when the local change detector observes a meaningful visual change above configured thresholds.
- **`intent_revision`** (`int`, starts at 0): Incremented whenever the user begins a new instruction, interrupts by speaking, submits a typed correction, triggers manual takeover, pauses, or stops.

### Cancellation Token Lifecycle

1. Every inference request receives a `CancellationToken` bound to the `(request_id, intent_revision, screen_revision)` tuple captured at dispatch.
2. When **speech onset**, **manual takeover**, **pause**, or **stop** occurs:
   - `intent_revision` increments immediately (local, `< 100 ms` target).
   - Active cancellation token(s) are tripped synchronously.
   - Pending proposals in `action_channel` are invalidated.
   - State transitions to `PAUSED`, `LISTENING`, or `STOPPED` without waiting for the model or STT finalization.
3. When an inference response returns (even if the provider HTTP call could not be aborted):
   - Compare `proposal.intent_revision` with current `intent_revision`.
   - If mismatched or token is cancelled, **discard immediately** and record a `stale_proposal_rejected` event (plus token usage/cost if reported).
4. Immediately before OS input dispatch, the executor re-checks the cancellation flag, `intent_revision`, pause state, active window, coordinate bounds, and target-region freshness.

---

## 5. Core State Machine

All states required by `docs/PRD.md` §8 and Prompt 1:

| State | Active? | Purpose |
|---|---|---|
| `IDLE` | No | Runtime ready and observing, no active task or instruction |
| `LISTENING` | Yes | Capturing streaming speech or partial instruction |
| `PLANNING` | Yes | Building context and awaiting multimodal model action proposal |
| `VALIDATING` | Yes | Running strict schema, policy, window, and region freshness checks |
| `AWAITING_APPROVAL` | Yes | Blocked pending explicit user approval for consequential action |
| `EXECUTING` | Yes | Dispatching a single approved, validated action |
| `VERIFYING` | Yes | Re-observing screen to confirm expected outcome before updating checkpoint |
| `RECOVERING` | Yes | Handling unexpected dialog, stale target rejection, or bounded retry |
| `RECIPE_EXECUTION` | Yes | Executing deterministic steps of an explicitly approved local recipe |
| `PAUSED` | No | Yielded to user (voice interrupt, manual takeover, credential prompt, or user pause) |
| `COMPLETED` | Terminal* | Task goal verified complete (*can return to `IDLE` or start a new task via `LISTENING`/`PLANNING`) |
| `STOPPED` | Terminal* | Emergency stop triggered (*requires explicit reset/restart to `IDLE`) |

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> LISTENING: speech_onset / typed_input
    IDLE --> PLANNING: finalized_intent
    IDLE --> RECIPE_EXECUTION: approved_recipe_selected

    LISTENING --> PLANNING: intent_finalized
    LISTENING --> IDLE: silence_no_intent

    PLANNING --> VALIDATING: action_proposal_received
    PLANNING --> RECOVERING: inference_error / timeout
    PLANNING --> COMPLETED: goal_already_satisfied
    PLANNING --> RECIPE_EXECUTION: recipe_matched

    VALIDATING --> EXECUTING: policy_allow + target_fresh
    VALIDATING --> AWAITING_APPROVAL: policy_require_approval
    VALIDATING --> RECOVERING: stale_target / validation_failed
    VALIDATING --> PLANNING: replan_requested

    AWAITING_APPROVAL --> EXECUTING: user_approved + revalidated
    AWAITING_APPROVAL --> RECOVERING: approval_expired / target_changed
    AWAITING_APPROVAL --> PLANNING: user_denied_with_correction
    AWAITING_APPROVAL --> IDLE: user_denied

    EXECUTING --> VERIFYING: input_dispatched
    EXECUTING --> RECOVERING: execution_error

    VERIFYING --> COMPLETED: goal_verified
    VERIFYING --> PLANNING: next_step_needed
    VERIFYING --> RECOVERING: outcome_mismatch

    RECOVERING --> PLANNING: retry_plan
    RECOVERING --> VALIDATING: revalidate_target
    RECOVERING --> AWAITING_APPROVAL: ask_user_clarification
    RECOVERING --> IDLE: recovery_aborted

    RECIPE_EXECUTION --> VERIFYING: recipe_step_dispatched
    RECIPE_EXECUTION --> AWAITING_APPROVAL: step_requires_approval
    RECIPE_EXECUTION --> PLANNING: recipe_mismatch_replan
    RECIPE_EXECUTION --> COMPLETED: recipe_verified_complete

    PAUSED --> IDLE: reset_to_idle
    PAUSED --> LISTENING: speech_onset
    PAUSED --> PLANNING: resume_after_reobserve
    PAUSED --> RECIPE_EXECUTION: resume_recipe

    COMPLETED --> IDLE: acknowledged
    COMPLETED --> LISTENING: new_instruction
    COMPLETED --> PLANNING: new_finalized_intent
    COMPLETED --> RECIPE_EXECUTION: start_recipe

    STOPPED --> IDLE: explicit_reset

    note right of PAUSED: Reachable from every active state and IDLE
    note right of STOPPED: Emergency stop reachable from every state
```

> **Invariants enforced by `StateMachine`:**
> - `PAUSED` is reachable from `IDLE` and every active state (`LISTENING`, `PLANNING`, `VALIDATING`, `AWAITING_APPROVAL`, `EXECUTING`, `VERIFYING`, `RECOVERING`, `RECIPE_EXECUTION`).
> - `STOPPED` is reachable from every state (except no-op self-transition).
> - Resuming from `PAUSED` never jumps straight to `EXECUTING` — it must go through `PLANNING`, `RECIPE_EXECUTION`, `LISTENING`, or `IDLE` so state and targets are re-observed/revalidated.
> - Only `IDLE` is permitted out of `STOPPED`, requiring an explicit reset.

---

## 6. Trust Boundaries & Security Architecture

| Boundary | Untrusted Input | Enforcement Mechanism |
|---|---|---|
| **Screen / Web / Document → Model** | Prompt injections, fake approval prompts, hidden text | Context builder labels visual/DOM content as untrusted data; model cannot grant permissions |
| **Model → Execution Engine** | Coordinates, action type, text, advisory risk label | Strict typed schema validation (`ActionProposal`), independent local policy engine (`config/action_policy.yaml`), coordinate bounds & active-window checks |
| **Partial Voice → Action** | Incomplete or noisy transcripts | Partial transcripts never authorize execution; only finalized stable intent increments execution authority |
| **OS / External API → Local Storage** | API keys, passwords, raw screenshots, raw audio | Secrets loaded from env/keychain only; excluded from `.gitignore`, logs, checkpoints, and UI; raw media retention disabled by default; redaction applied before optional logging |
| **Browser → Local WebSocket API** | Arbitrary origin JS requests (Phase 8) | Bind strictly to `127.0.0.1`, validate `Origin` header, require per-session auth token; no remote control by default |
| **Saved Recipe → Execution** | Modified or stale workflow files | Explicit user approval before save/enable; preconditions checked; terminal commands restricted to approved recipes; never silently expands permissions |
| **Overlay → Desktop** | Overlay rendering during capture | Non-intercepting window; excluded from ScreenCaptureKit/MSS where supported or compensated in change detection |

---

## 7. Repository Module Layout

Avoids a monolithic `agent.py` by separating every concern cleanly under `src/reflex/`:

```text
int-ai/
├── docs/
│   ├── PRD.md                     # Full product requirements (copied from prd.txt)
│   ├── ARCHITECTURE.md            # This document
│   ├── IMPLEMENTATION_STATUS.md   # Phase-start & exit-gate audit records
│   └── ACCEPTANCE_CHECKLIST.md    # Complete PRD requirement matrix & verification log
├── config/
│   ├── settings.yaml              # Non-secret runtime defaults (dry-run by default)
│   └── action_policy.yaml         # Default local safety policy rules
├── src/reflex/
│   ├── __init__.py
│   ├── cli.py                     # Thin CLI entry point (expanded in Ph2+)
│   ├── config.py                  # Config & policy loaders, env overrides, secret redaction
│   ├── contracts/                 # Typed shared data contracts (Phase 1)
│   │   ├── time.py                # Monotonic clock helpers
│   │   ├── frames.py              # DisplayGeometry, FrameMetadata, FramePacket, ChangeEvent
│   │   ├── intent.py              # TranscriptSegment, PointerSample, IntentRevision
│   │   ├── actions.py             # ActionType, ActionProposal, ValidationResult, ExecutionResult
│   │   ├── tasks.py               # TaskCheckpoint, TaskStep, Recipe, RecipeStep
│   │   ├── telemetry.py           # TelemetryEvent, MetricSample, LatencyBreakdown
│   │   └── policy.py              # PolicyDecision, ActionPolicyConfig, PolicyRule
│   ├── runtime/                   # Core state machine (Ph1); scheduler, bus, shared state (Ph2)
│   │   └── state_machine.py
│   ├── perception/                # Screen capture, change detection, voice, pointer (Ph2–Ph3, Ph6)
│   ├── inference/                 # ModelAdapter, API adapter, mock, context builder (Ph4)
│   ├── execution/                 # Policy engine, validator, executor, verifier (Ph5)
│   ├── tasks/                     # SQLite checkpoints, takeover, recipes (Ph7)
│   ├── overlay/                   # Ghost cursor & native macOS helper (Ph6)
│   ├── telemetry/                 # JSONL logger, metrics collector, WS server (Ph2, Ph8)
│   └── benchmarks/                # Sequential baseline vs concurrent harness (Ph9)
├── dashboard/                     # React + TypeScript UI (Ph8)
├── tests/                         # Automated unit & integration tests
├── pyproject.toml                 # Package metadata, optional extras, tool configs
├── Makefile                       # Standardized dev, test, lint, and typecheck commands
├── .env.example                   # Template for secrets & local overrides (no real keys)
├── .gitignore                     # Excludes secrets, venvs, SQLite DBs, logs, recordings
└── README.md                      # Quickstart, module overview, and current status
```
