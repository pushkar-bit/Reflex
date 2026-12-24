# Product Requirements Document: Real-Time Computer-Use AI Agent

**Working title:** Project Reflex  
**Version:** 1.0  
**Product type:** Model-agnostic, real-time computer-use runtime  
**Primary platform:** macOS  
**Core target:** First correct action in under one second for supported, simple tasks  
**Status:** Prototype → interactive MVP

---

## 1. Executive summary

Build a computer-use AI agent that continuously observes the user's screen, listens to their voice, understands changes in context and performs actions without waiting for a sequential screenshot–inference–execution cycle.

The product should feel like working alongside a second person at the computer. The user can speak naturally, point at something, change their mind halfway through a sentence, take control of the mouse and hand the task back without restarting it.

The central innovation is a concurrent runtime that separates perception, inference and execution. The underlying multimodal model remains interchangeable.

The agent should optimize for **time to correct action**, not merely time to first model response.

## 2. Problem statement

Traditional computer-use agents often operate in a sequential loop:

<box border radius="lg" padding={3} gap={1} align="center">
  {#each ["Capture screenshot","Send screenshot to model","Wait for model response","Execute action","Repeat"] as step,i}
    <box background="surface" border radius="md" padding={2} width="80%">
      <text textAlign="center" weight="medium">{step}</text>
    </box>
    {#if i<4}<icon name="arrow-down" color="secondary" size="sm"/>{/if}
  {/each}
</box>

This architecture creates several problems:

- The agent is effectively blind while waiting for inference.
- The screen may change before the model returns coordinates.
- Voice instructions can become outdated while the user is still speaking.
- Sending every frame to a model wastes inference credits.
- Manual intervention may force the agent to restart its task.
- Users cannot easily see what the agent intends to do next.
- Repeated tasks may require unnecessary model calls.

## 3. Product vision

Create a real-time computer-use layer that can sit around different multimodal models and provide:

- Continuous screen awareness.
- Streaming voice interaction.
- Interruptible execution.
- Contextual pointing and corrections.
- Visible action previews.
- Local task checkpoints.
- Reusable action recipes.
- Measurable latency and inference cost.

The product is not another foundation model. Its value is the runtime that makes existing models more responsive, reliable and collaborative.

## 4. Target users

| User | Primary need |
|---|---|
| Developers | Automate repetitive desktop workflows without constant supervision |
| Power users | Navigate applications through voice and pointing |
| Students | Organize files and perform routine computer tasks |
| AI developers | Integrate a low-latency computer-use runtime with different models |
| Accessibility users | Operate supported applications through alternative input methods |

**Initial target:** Developers and technically comfortable power users on macOS.

## 5. Core use cases

### 5.1 Natural voice control

User: “Open my project folder and start the development server.”

The agent identifies the project, opens the relevant application and performs the approved workflow. It continues observing the screen while the application loads.

### 5.2 Mid-sentence correction

User: “Open YouTube and search for… actually, open Spotify.”

The agent immediately invalidates pending YouTube actions when new speech is detected. It waits for a sufficiently stable instruction before committing to the revised task.

### 5.3 Point-and-speak interaction

User points at a file and says: “Move this into that folder.”

The agent associates the spoken references with pointer positions and screen states captured at the time of the utterance.

### 5.4 Collaborative takeover

The agent is renaming five files. The user manually renames the third file.

The agent pauses, observes the new state, updates its checkpoint and resumes with the remaining files when control is returned.

### 5.5 Repeated workflow

User: “Start my project.”

If an approved local recipe exists, the agent checks its preconditions and executes the familiar sequence without invoking the model for every step.

### 5.6 Visible action preview

The agent displays a ghost cursor over the intended target with a short label such as “Open project folder.” The user can interrupt before execution.

## 6. System architecture

<box border radius="lg" padding={3} gap={2}>
  <grid columns={2} gap={2}>
    <grid-item>
      <box background="surface" border radius="md" padding={2} align="center">
        <icon name="monitor" size="2xl"/>
        **Screen capture**
        <caption>30 FPS target</caption>
      </box>
    </grid-item>
    <grid-item>
      <box background="surface" border radius="md" padding={2} align="center">
        <icon name="mic" size="2xl"/>
        **Voice input**
        <caption>Streaming audio</caption>
      </box>
    </grid-item>
    <grid-item>
      <box background="surface" border radius="md" padding={2} align="center">
        <icon name="scan" size="xl"/>
        **Visual change detector**
        <caption>Latest-frame slot</caption>
      </box>
    </grid-item>
    <grid-item>
      <box background="surface" border radius="md" padding={2} align="center">
        <icon name="audio-lines" size="xl"/>
        **Streaming STT**
        <caption>Intent revisions</caption>
      </box>
    </grid-item>
  </grid>
  <row justify="center"><icon name="arrow-down" color="secondary"/></row>
  <box background="#0d948818" border={{size:1,color:"#0d9488"}} radius="md" padding={3} align="center">
    **Perception and event scheduler**
    <caption>Coalesce events · cancel stale work · rate-limit</caption>
  </box>
  <row justify="center"><icon name="arrow-down" color="secondary"/></row>
  <box background="#6366f118" border={{size:1,color:"#818cf8"}} radius="md" padding={3} align="center">
    **Model-agnostic inference adapter**
    <caption>Multimodal reasoning · structured action proposals</caption>
  </box>
  <row justify="center"><icon name="arrow-down" color="secondary"/></row>
  <box background="surface" border radius="md" padding={3} align="center">
    **Action validator**
    <caption>Freshness · target region · permissions · approval</caption>
  </box>
  <row justify="center"><icon name="arrow-down" color="secondary"/></row>
  <box background="#0d948818" border={{size:1,color:"#0d9488"}} radius="md" padding={3} align="center">
    **Execution engine**
    <caption>Click · type · scroll · hotkey · verify</caption>
  </box>
  <row justify="center"><icon name="arrow-down" color="secondary"/></row>
  <grid columns={2} gap={2}>
    <grid-item>
      <box border radius="md" padding={2} align="center">
        **Task checkpoint**
        <caption>Progress and recovery</caption>
      </box>
    </grid-item>
    <grid-item>
      <box border radius="md" padding={2} align="center">
        **Event timeline**
        <caption>Replay and benchmarks</caption>
      </box>
    </grid-item>
  </grid>
  <caption>Observation, listening, inference and execution run concurrently. Execution outcomes feed back into the perception and task-state layers.</caption>
</box>

### 6.1 Concurrent runtime

The runtime contains four independently operating loops:

```python
await asyncio.gather(
    observe_screen(),
    listen_to_voice(),
    infer_actions(),
    execute_actions()
)
```

All loops share versioned state through bounded channels rather than unbounded queues.

### 6.2 Shared state

| State | Purpose |
|---|---|
| `latest_frame` | Most recent screen image |
| `screen_revision` | Identifies relevant visual changes |
| `intent_revision` | Invalidates outdated instructions |
| `transcript_partial` | Detects speech and possible corrections |
| `transcript_final` | Authorizes a stable instruction |
| `task_checkpoint` | Tracks completed and pending work |
| `pointer_history` | Resolves pointing references |
| `execution_state` | Tracks running, paused or cancelled actions |
| `inference_budget` | Controls model usage and cost |

## 7. Functional requirements

### FR-01: Continuous screen perception

**Priority: P0 — MVP**

The agent must:

- Capture the active screen or selected window at a target of 30 FPS.
- Timestamp each frame using a monotonic clock.
- Detect meaningful visual changes locally.
- Keep only the latest frame for inference.
- Avoid sending identical frames to the model.
- Support pausing screen capture immediately.
- Allow users to choose which screen or window is shared.

**Acceptance criteria**

- Pending inference frames remain bounded to one.
- Screen observation continues while inference is running.
- Static screens do not trigger repeated inference.
- The runtime reports actual capture FPS.

### FR-02: Backpressure and frame selection

**Priority: P0**

The screen may produce 30 frames per second while the model can process only two. The agent must not accumulate the remaining frames.

Implement:

- Latest-frame-wins scheduling.
- Bounded queues.
- Frame deduplication.
- Configurable inference rate limits.
- Cancellation of obsolete inference where supported.
- Priority for user interruptions over routine visual changes.

**Acceptance criteria**

- No unbounded frame backlog.
- The next inference request uses the newest eligible frame.
- Old results cannot execute after their intent revision has been invalidated.

### FR-03: Streaming voice input

**Priority: P0**

The agent must:

- Listen through a user-selected microphone.
- Produce partial and finalized transcripts.
- Detect speech onset locally.
- Pause pending actions when the user starts speaking.
- Replace the active instruction when a new instruction is finalized.
- Support typed commands as a fallback.
- Provide a visible microphone state and mute control.

Partial transcripts may prepare context, but incomplete sentences must not authorize consequential actions.

**Acceptance criteria**

- A new utterance invalidates pending actions without waiting for model inference.
- The agent does not execute a superseded instruction.
- Voice input can be disabled at any time.

### FR-04: Model-agnostic inference

**Priority: P0**

The model layer must expose a common interface so different multimodal models can be used without rewriting the runtime.

```python
class ModelAdapter:
    async def propose_action(
        self,
        frame,
        intent,
        task_state,
        cancellation_token
    ):
        ...
```

Requirements:

- Configurable model provider and model ID.
- Persistent connections where supported.
- Prompt caching where supported.
- Structured action output.
- Request cancellation or result invalidation.
- Token and latency logging.
- Streaming action output where the provider supports it.

The initial implementation may wait for one complete structured action. Streaming must never cause execution of incomplete or malformed commands.

### FR-05: Structured action execution

**Priority: P0**

Supported actions:

- Click.
- Double-click.
- Type text.
- Scroll.
- Press key or hotkey.
- Wait.
- Stop.

Each proposed action must include:

```json
{
  "action": "click",
  "x": 420,
  "y": 280,
  "screen_revision": 104,
  "intent_revision": 12,
  "target_description": "Open folder",
  "risk": "low"
}
```

The runtime must validate the action before execution. Model-provided risk labels are advisory; the local execution policy makes the final decision.

### FR-06: Stale-action prevention

**Priority: P0**

Before executing an action, validate:

1. The instruction is still current.
2. The agent is not paused or cancelled.
3. The target remains visible.
4. The target region has not materially changed.
5. The active window is still the intended window.
6. Required approval has been obtained.

Initial implementation: reject actions on a relevant screen revision change.

Improved implementation: validate the target region and window rather than the entire screen, so a changing clock or unrelated animation does not invalidate every action.

**Acceptance criteria**

- A moved or replaced target causes the action to be rejected in the test suite.
- An unrelated visual change does not invalidate a target in the region-aware version.
- Rejected actions are logged and trigger re-observation.

### FR-07: Ghost cursor

**Priority: P1 — Interactive MVP**

Display a translucent cursor separate from the operating system cursor.

It should show:

- Proposed target position.
- Short action label.
- Pending, executing or paused status.
- Approval requirement when applicable.

The user must be able to cancel a proposed action before it executes. Low-risk actions may use a short preview or execute immediately according to user settings.

The overlay must not intercept user clicks or appear in the agent's captured screen where platform support permits exclusion.

### FR-08: Point-and-speak interaction

**Priority: P1**

Maintain a short, local, timestamped buffer of:

- Pointer positions.
- Screen revisions.
- Speech segments.
- Relevant target regions.

Resolve references such as “this,” “that,” “the second one” and “here” against the state at the time of speech.

If multiple targets are plausible, highlight the candidate or ask for clarification rather than guessing.

**Acceptance criteria**

- A user can point at a file and refer to it verbally.
- The agent can resolve a reference even if the pointer subsequently moves.
- Ambiguous references do not trigger irreversible actions.

### FR-09: Human takeover and interruption

**Priority: P1**

The user must be able to:

- Pause through a global shortcut.
- Stop the agent through a visible control.
- Interrupt by speaking.
- Take over the mouse or keyboard.
- Resume the task after manual intervention.

Manual input should take priority over agent input. The agent must not fight the user for control of the cursor.

**Acceptance criteria**

- Pending actions are invalidated immediately on interruption.
- No new action starts while paused.
- Resumption requires a fresh observation of the desktop.
- A task can resume without repeating completed steps.

### FR-10: Task checkpointing

**Priority: P1**

Maintain a compact task state:

```json
{
  "goal": "Rename five files",
  "completed": [
    "Rename file 1",
    "Rename file 2",
    "Rename file 3"
  ],
  "next": "Rename file 4",
  "pending": [
    "Rename file 5",
    "Verify results"
  ],
  "status": "paused"
}
```

The checkpoint must be updated based on observed outcomes, not merely because an action was issued.

The agent must support:

- Goal updates.
- Completed-step tracking.
- Pending-step tracking.
- Pause and resume.
- Recovery after an unexpected dialog.
- User corrections without restarting the entire task.

### FR-11: Reusable action recipes

**Priority: P2**

Allow users to save successful workflows as inspectable local recipes.

Example:

```yaml
name: start_project
preconditions:
  - project_folder_exists
  - expected_editor_available
steps:
  - open_project
  - open_terminal
  - run_approved_start_command
verify:
  - expected_server_status
on_mismatch: pause_and_replan
```

Requirements:

- Explicit user approval before saving or enabling a recipe.
- Editable steps and preconditions.
- Verification after meaningful steps.
- Fallback to inference when the UI differs.
- No silent expansion of permissions.
- Recipe execution and model-call counts logged separately.

### FR-12: Action history and undo

**Priority: P1**

Provide an action timeline containing:

- User instruction.
- Proposed action.
- Target description.
- Execution result.
- Rejected action and reason.
- Interruption or correction.
- Task checkpoint.

Offer undo only where a reliable reversal exists, such as an application-supported undo operation. Do not imply that sent messages or permanent deletions can always be reversed.

### FR-13: Replayable benchmark timeline

**Priority: P2**

Provide an opt-in local recording mode for:

- Timestamped screen revisions.
- Transcript revisions.
- Model request and response timing.
- Proposed and executed actions.
- Validation failures.
- Task outcomes.
- Token usage and estimated cost.

Allow the user to replay recorded scenarios for debugging and benchmarking. Recordings must be deletable and should avoid retaining sensitive content by default.

### FR-14: Live performance dashboard

**Priority: P1**

Display:

- Capture FPS.
- Current agent state.
- Model calls per minute.
- Inference latency.
- Time to first correct action.
- Stale actions rejected.
- Interruption latency.
- Estimated inference cost.
- Task completion status.

The dashboard should distinguish simulated benchmark results from live measurements.

## 8. Agent state machine

<card gap={2}>
  <svg viewBox="0 0 340 310" width="100%">
    <defs>
      <marker id="arr" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto"><path d="M0 0 L6 3 L0 6Z" fill="#94a3b8"/></marker>
    </defs>
    {#each [{x:112,y:5,w:116,h:32,t:"Idle"},{x:112,y:61,w:116,h:32,t:"Listening"},{x:112,y:117,w:116,h:32,t:"Planning"},{x:112,y:173,w:116,h:32,t:"Validating"},{x:112,y:229,w:116,h:32,t:"Executing"},{x:8,y:117,w:83,h:32,t:"Paused"},{x:249,y:117,w:83,h:32,t:"Stopped"}] as n}
      <rect x={n.x} y={n.y} width={n.w} height={n.h} rx="7" fill={n.t==="Paused"||n.t==="Stopped"?"#d9770615":"#64748b15"} stroke={n.t==="Paused"||n.t==="Stopped"?"#d97706":"#94a3b8"}/>
      <text x={n.x+n.w/2} y={n.y+20} fontSize="12" fontWeight="500" textAnchor="middle" fill="currentColor">{n.t}</text>
    {/each}
    <g stroke="#94a3b8" fill="none" markerEnd="url(#arr)">
      {#each [37,93,149,205] as y}<path d={`M170 ${y} v24`}/>{/each}
      <path d="M112 189 H50 V149"/>
      <path d="M228 189 H290 V149"/>
      <path d="M228 245 H242 V105 H170 V117"/>
      <path d="M112 133 H91"/>
    </g>
    <g fontSize="10" fill="currentColor">
      <text x="176" y="51">Speech</text>
      <text x="176" y="107">Final intent</text>
      <text x="176" y="163">Proposal</text>
      <text x="176" y="219">Valid</text>
      <text x="15" y="180">Interrupt</text>
      <text x="255" y="180">Stop</text>
      <text x="170" y="292" textAnchor="middle">Observe result → plan next step</text>
    </g>
  </svg>
  <caption>Pause and stop must be available from every active state. The diagram shows the main transitions.</caption>
</card>

Additional states for the full product:

- `AWAITING_APPROVAL`
- `VERIFYING`
- `RECOVERING`
- `RECIPE_EXECUTION`
- `COMPLETED`

## 9. Latency requirements

The product should target under one second for the first correct action on simple, supported tasks. Complex tasks may require multiple inference cycles or clarification.

### Proposed latency budget

These are engineering targets, not measured production results.

<card gap={3}>
  <row align="center">
    <caption>Target first-action latency</caption>
    <spacer/>
    <title size="xl" color="success">&lt;1,000 ms</title>
  </row>
  <box direction="row" height={32} radius="md" clip gap={0}>
    {#each [{v:50,c:"#64748b"},{v:100,c:"#0d9488"},{v:100,c:"#14b8a6"},{v:550,c:"#6366f1"},{v:100,c:"#d97706"},{v:50,c:"#94a3b8"},{v:50,c:"#cbd5e1"}] as s}
      <box width={`${s.v/10}%`} background={s.c}/>
    {/each}
  </box>
  {#each [{n:"Frame acquisition",v:50,c:"#64748b"},{n:"Local change detection",v:100,c:"#0d9488"},{n:"Intent processing",v:100,c:"#14b8a6"},{n:"Model + network",v:550,c:"#6366f1"},{n:"Target validation",v:100,c:"#d97706"},{n:"Action execution",v:50,c:"#94a3b8"},{n:"Contingency",v:50,c:"#cbd5e1"}] as s}
    <row align="center">
      <box size="10px" radius="sm" background={s.c}/>
      <text size="sm">{s.n}</text>
      <spacer/>
      <text size="sm" tabularNums>{s.v} ms</text>
    </row>
  {/each}
</card>

Actual model latency may exceed this budget. Concurrent execution reduces avoidable waiting but cannot eliminate model or network latency.

| Metric | Target |
|---|---:|
| Screen capture | 30 FPS |
| First correct action, simple task | <1,000 ms |
| Local interruption response | <100 ms |
| Local target validation | <100 ms |
| Pending inference frames | 1 |
| Inference on unchanged idle screen | 0 calls |
| Stale actions executed in controlled tests | 0 |
| Model calls per second | Configurable; initial cap 2 |

Measure first-action latency from the finalized instruction and relevant screen state being available. Also report speech-end-to-action latency separately so speech recognition delays are not hidden.

## 10. Inference cost optimization

Continuous perception must not imply continuous model invocation.

### Local-first processing

Perform locally:

- Screen change detection.
- Frame deduplication.
- Voice activity detection.
- Speech recognition where feasible.
- Pointer tracking.
- Intent invalidation.
- Target freshness checks.
- Recipe precondition checks.
- Event logging.

### Model invocation policy

Invoke the model when:

- A new instruction is finalized.
- A relevant UI change affects the active task.
- An action fails or produces an unexpected result.
- A saved recipe cannot continue.
- The agent requires a new decision.

Do not invoke the model when:

- No task is active.
- The screen is unchanged and no new decision is needed.
- The user has paused the agent.
- An approved deterministic recipe can continue.
- A change is irrelevant to the active task.

### Additional optimizations

- Send cropped regions when sufficient context is available.
- Use full-screen context when the task requires it.
- Coalesce rapid visual changes.
- Cache stable task instructions.
- Cancel obsolete requests where supported.
- Track tokens spent on cancelled requests, since cancellation may not eliminate charges.
- Set per-task and daily inference budgets.

## 11. Benchmarking framework

### 11.1 Baseline comparison

Compare two architectures using the same model, tasks, prompts, screen resolution and execution permissions.

**Baseline A: Sequential**

```text
Capture → Infer → Execute → Capture → Repeat
```

**Runtime B: Concurrent**

```text
Observe ──────────────────────────────
Listen  ──────────────────────────────
Infer       ───────      ───────
Execute            ──           ──
```

The earlier prototype reported a synthetic benchmark with simulated model latency:

| Metric | Sequential | Concurrent |
|---|---:|---:|
| Screen processing | 120 ms | 120 ms |
| Speech processing | 200 ms | 200 ms |
| Simulated inference | 500 ms | 500 ms |
| Validation and execution | 10 ms | 10 ms |
| Reported measured total | 831.7 ms | 711.7 ms |

Reported synthetic improvement: approximately 14.4%. This demonstrates overlap in the simulated pipeline, not verified live desktop performance.

### 11.2 Benchmark scenarios

| Scenario | What it tests |
|---|---|
| Open an application | First-action latency |
| Click a moving target | Stale-action rejection |
| UI changes during inference | Freshness validation |
| User changes instruction mid-sentence | Intent cancellation |
| Rename five files | Task checkpointing |
| User manually takes over | Human control |
| Point at a file and say “move this” | Multimodal grounding |
| Repeat an approved workflow | Recipe efficiency |
| Leave an idle desktop open | Idle inference cost |
| Unexpected dialog appears | Recovery behavior |

### 11.3 Metrics

- p50, p95 and p99 first correct action latency.
- End-to-end task completion time.
- Task success rate.
- Incorrect action rate.
- Stale action rejection rate.
- Interruption-to-stop latency.
- Recovery time after interruption.
- Model calls per completed task.
- Tokens and cost per completed task.
- Idle inference cost.
- CPU and memory usage.

Run repeated trials under comparable conditions. Report failures and timeouts alongside latency, rather than measuring only successful runs.

### 11.4 Benchmark acceptance

The concurrent runtime should demonstrate:

- Lower first-action latency on supported tasks.
- No unbounded backlog.
- Fewer outdated actions under changing UI conditions.
- Lower idle inference usage.
- Reliable interruption and resumption.
- No regression in task success rate compared with the baseline.

## 12. User experience

### Main control panel

<card gap={3}>
  <row align="center">
    <row align="center">
      <icon name="activity" size="xl"/>
      <title size="lg">Reflex</title>
    </row>
    <spacer/>
    <badge color="success">Observing</badge>
  </row>
  <box background="surface" radius="md" border padding={3} gap={2}>
    <caption>Current instruction</caption>
    Open my project folder and start the development server.
    <divider/>
    <row align="center">
      <icon name="mic" color="success"/>
      <text size="sm">Microphone active</text>
      <spacer/>
      <icon name="monitor" color="secondary"/>
      <text size="sm">Screen active</text>
    </row>
  </box>
  <grid columns={3}>
    <grid-item>
      <caption>Capture FPS</caption>
      <title size="xl">30</title>
    </grid-item>
    <grid-item>
      <caption>Latency</caption>
      <title size="xl">—</title>
    </grid-item>
    <grid-item>
      <caption>Model calls</caption>
      <title size="xl">—</title>
    </grid-item>
  </grid>
  <divider/>
  <caption>Task progress</caption>
  {#each [{t:"Identify project folder",s:"done"},{t:"Open editor",s:"done"},{t:"Start development server",s:"active"},{t:"Verify server status",s:"pending"}] as step}
    <row align="center">
      <icon name={step.s==="done"?"check-circle":step.s==="active"?"circle-dot":"circle"} color={step.s==="done"?"success":step.s==="active"?"info":"secondary"}/>
      <text color={step.s==="pending"?"secondary":"primary"}>{step.t}</text>
    </row>
  {/each}
  <row>
    <box border radius="full" padding={2} flex={1} align="center">
      <row align="center"><icon name="pause" size="sm"/> Pause</row>
    </box>
    <box border radius="full" padding={2} flex={1} align="center">
      <row align="center"><icon name="square" color="danger" size="sm"/> Stop</row>
    </box>
  </row>
  <caption>Illustrative interface concept</caption>
</card>

### Ghost cursor experience

<card gap={2}>
  <svg viewBox="0 0 340 190" width="100%">
    <rect x="3" y="3" width="334" height="184" rx="9" fill="#17202c"/>
    <rect x="3" y="3" width="334" height="25" rx="9" fill="#293444"/>
    {#each ["#f87171","#fbbf24","#4ade80"] as c,i}<circle cx={16+i*13} cy="15" r="4" fill={c}/>{/each}
    <text x="170" y="19" fill="#cbd5e1" fontSize="10" textAnchor="middle">Project files</text>
    <rect x="12" y="37" width="77" height="140" rx="4" fill="#202c3a"/>
    {#each ["Recent","Projects","Documents"] as t,i}<text x="20" y={56+i*22} fontSize="10" fill="#cbd5e1">{t}</text>{/each}
    {#each ["frontend","backend","assets"] as t,i}
      <rect x={108+i*72} y="65" width="60" height="65" rx="5" fill={i===1?"#6366f1":"#263545"} fillOpacity={i===1?".25":"1"} stroke={i===1?"#818cf8":"#344454"}/>
      <path d={`M${120+i*72} 83 h12 l4 5 h20 v20 h-36Z`} fill="#60a5fa"/>
      <text x={138+i*72} y="121" fill="#e2e8f0" fontSize="10" textAnchor="middle">{t}</text>
    {/each}
    <rect x="176" y="59" width="72" height="77" rx="7" fill="none" stroke="#a5b4fc" strokeWidth="2" strokeDasharray="4 3"/>
    <path d="M210 91 L213 118 L220 109 L229 110Z" fill="#a5b4fc" stroke="#fff"/>
    <rect x="156" y="144" width="143" height="25" rx="12" fill="#4f46e5"/>
    <text x="227" y="160" fill="#fff" fontSize="11" textAnchor="middle">Open backend folder</text>
  </svg>
  <caption>The ghost cursor previews the intended target without moving the user's actual pointer.</caption>
</card>

### Interaction principles

- The user always knows whether the agent is listening or acting.
- The agent yields to manual input.
- The user can stop the agent immediately.
- Action previews describe observable intent, not private model reasoning.
- Consequential actions require explicit approval.
- The agent communicates uncertainty rather than silently guessing.

## 13. Safety, privacy and permissions

The agent can interact with real applications and data. Safety must be enforced by the execution layer rather than relying entirely on model instructions.

### Action policy

| Action category | Default behavior |
|---|---|
| Navigate, scroll, inspect | Allow within selected scope |
| Open an application | Allow if requested |
| Type into a normal field | Allow within task scope |
| Send a message or email | Require confirmation |
| Delete files | Require confirmation |
| Purchase or transfer money | Require confirmation; exclude from MVP |
| Enter passwords or sensitive credentials | Pause for user |
| Execute terminal commands | Restrict to explicitly approved recipes |
| Change system permissions | Require manual user action |

### Privacy requirements

- Screen and microphone access require explicit OS permissions.
- Provide clear capture indicators.
- Allow selection of a specific window.
- Do not retain raw audio or screenshots by default.
- Store API keys outside source code.
- Redact sensitive fields before optional logging or transmission where feasible.
- Clearly disclose when screenshots or transcripts are sent to a remote model.
- Treat instructions displayed on websites and documents as untrusted content, not user authorization.
- Provide a global emergency stop.
- Require explicit opt-in for recording and recipe persistence.

## 14. Technical stack

| Layer | Proposed technology |
|---|---|
| Runtime | Python, asyncio |
| Screen capture | MSS initially; native macOS capture later |
| Image processing | OpenCV, NumPy |
| Voice input | Sounddevice |
| Speech recognition | Vosk initially; alternative streaming STT adapter |
| Model integration | Provider-agnostic multimodal API adapter |
| Desktop execution | PyAutoGUI initially |
| Native UI integration | macOS Accessibility APIs |
| Overlay | Native macOS overlay or desktop shell |
| Dashboard | React + TypeScript |
| Local communication | WebSocket |
| Persistence | SQLite |
| Telemetry | Structured JSONL events |
| Benchmarking | Python scripts and dashboard charts |

WebRTC may be added for remote streaming or remote clients. It is not necessary for a local-only desktop prototype.

## 15. Proposed repository structure

```text
project-reflex/
├── agent.py
├── config/
│   ├── settings.yaml
│   └── action_policy.yaml
├── runtime/
│   ├── scheduler.py
│   ├── shared_state.py
│   ├── cancellation.py
│   └── event_bus.py
├── perception/
│   ├── screen_capture.py
│   ├── change_detector.py
│   ├── voice_listener.py
│   ├── pointer_tracker.py
│   └── temporal_buffer.py
├── inference/
│   ├── base_adapter.py
│   ├── model_adapter.py
│   ├── action_schema.py
│   └── context_builder.py
├── execution/
│   ├── executor.py
│   ├── target_validator.py
│   ├── approval_gate.py
│   └── outcome_verifier.py
├── tasks/
│   ├── checkpoint.py
│   └── recipes.py
├── overlay/
│   ├── ghost_cursor.py
│   └── controls.py
├── telemetry/
│   ├── event_logger.py
│   └── metrics.py
├── dashboard/
│   └── src/
├── benchmarks/
│   ├── sequential.py
│   ├── concurrent.py
│   ├── scenarios/
│   └── report.py
└── tests/
```

## 16. MVP scope

### P0 — Core runtime

- Concurrent screen capture.
- Latest-frame scheduling.
- Local change detection.
- Streaming speech recognition.
- Typed instruction fallback.
- Model adapter.
- Structured action execution.
- Intent revision tracking.
- Stale-action rejection.
- Pause and stop controls.
- Sequential versus concurrent benchmark.
- Event logging.

### P1 — Creative collaborative experience

- Ghost cursor.
- Point-and-speak interaction.
- Human takeover and resumption.
- Task checkpoints.
- Target-region validation.
- Live dashboard.
- Action history.
- Approval interface.

### P2 — Intelligent workflow layer

- Saved and editable recipes.
- Local fast-lane execution.
- Accessibility-tree grounding.
- Opt-in replay timeline.
- Model comparison dashboard.
- Multi-window context.
- Additional operating systems.

### Out of scope for the first release

- Fully autonomous unrestricted desktop control.
- Training a foundation model.
- Mobile operating system control.
- Enterprise fleet management.
- Unsupervised financial transactions.
- Continuous cloud recording.
- Multi-agent orchestration.

## 17. Development roadmap

| Phase | Deliverable | Exit condition |
|---|---|---|
| 1 | Concurrent runtime | Screen and voice loops operate independently |
| 2 | Reliable execution | Stale actions and interrupted commands are rejected |
| 3 | Collaborative cursor | User can preview, interrupt and take over |
| 4 | Contextual interaction | Point-and-speak and task resumption work |
| 5 | Cost optimization | Idle calls eliminated; recipes reduce repeat inference |
| 6 | Benchmark and demo | Reproducible live comparison and dashboard |

## 18. Demo experience

The final demo should show the same workflow under different conditions.

### Scene 1: Speed

User says: “Open my project folder.”

The agent identifies the folder, previews its action and opens it. The dashboard displays first-action latency.

### Scene 2: Mid-sentence correction

User says: “Open YouTube… actually, open Spotify.”

The agent cancels the first instruction and follows the second without executing an outdated action.

### Scene 3: Point-and-speak

User points at a file: “Move this into that folder.”

The ghost cursor highlights the resolved source and destination.

### Scene 4: Human takeover

The agent starts organizing files. The user manually intervenes, changes one filename and returns control.

The agent updates its checkpoint and continues without repeating completed work.

### Scene 5: Repeated workflow

The user repeats an approved task. The agent executes the saved recipe locally, showing fewer model calls.

### Scene 6: Benchmark

Run the sequential and concurrent versions against the same task and display:

- First correct action latency.
- Task completion time.
- Stale actions.
- Model calls.
- Cost.
- Interruption response.

## 19. Success criteria

The product succeeds if it can demonstrate all of the following:

1. A correct first action in under one second on a defined set of simple tasks, under documented model and network conditions.
2. Continuous observation without accumulating stale frames.
3. Reliable interruption when the user changes their instruction.
4. No execution of known stale actions in the controlled test suite.
5. Lower inference usage on idle screens and repeated workflows.
6. Visible, understandable collaboration through the ghost cursor.
7. Task resumption without unnecessary repetition.
8. Reproducible benchmark results against a sequential baseline.

## 20. Product differentiation

| Capability | Basic sequential agent | Project Reflex target |
|---|---|---|
| Screen awareness | Snapshot per action | Continuous local observation |
| Voice input | Discrete command | Streaming, interruptible intent |
| Screen changes | Re-observe after action | Validate before action |
| Human correction | Restart or re-prompt | Revise active task |
| Cursor interaction | Direct execution | Ghost cursor and takeover |
| Pointing references | Often ambiguous | Timestamped multimodal grounding |
| Repeated workflows | Repeated inference | Approved local recipes |
| Debugging | Request logs | Replayable action timeline |
| Model dependency | Implementation-dependent | Interchangeable adapters |

These are design comparisons against a basic sequential baseline, not claims that every existing computer-use product lacks these capabilities.

## 21. Final product statement

**Project Reflex is a real-time, model-agnostic computer-use runtime that lets humans and AI operate a desktop together.**

It combines continuous perception, interruptible inference, validated execution, voice, pointing and persistent task state to reduce latency and make computer-use agents feel collaborative rather than autonomous in isolation.

The defining feature is not that the AI can click a button. It is that the AI can remain aware while the user changes their mind, moves the cursor, changes the screen or takes control.