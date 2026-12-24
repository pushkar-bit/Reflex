import { useCallback, useEffect, useRef, useState } from "react";
import {
  appendEventPerCategory,
  filterEventsByCategory,
  fmtCost,
  fmtMs,
  stateBadgeClass,
  turnStatusBadgeClass,
} from "./format";
import type { RuntimeSnapshot, TelemetryEvent } from "./types";

type Tab = "session" | "tasks" | "performance" | "timeline" | "recipes" | "settings";

export function App() {
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [tab, setTab] = useState<Tab>("session");
  const [token, setToken] = useState<string>(
    () => new URLSearchParams(window.location.search).get("token") ?? ""
  );
  const [wsUrl, setWsUrl] = useState<string>(
    () => `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}/ws`
  );
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [snapshot, setSnapshot] = useState<RuntimeSnapshot | null>(null);
  const [events, setEvents] = useState<TelemetryEvent[]>([]);
  const [commandInput, setCommandInput] = useState("");
  const [filterCategory, setFilterCategory] = useState("all");
  const [muted, setMuted] = useState(false);

  // Recipe creator / editor
  const [recipeName, setRecipeName] = useState("");
  const [recipeStepAction, setRecipeStepAction] = useState("open_project");
  const [recipeStepDesc, setRecipeStepDesc] = useState("Open project folder");
  const [recipePrecond, setRecipePrecond] = useState("folder_exists");
  const [recipeApproved, setRecipeApproved] = useState(false);

  // Settings overrides
  const [fpsInput, setFpsInput] = useState("30");
  const [rpsInput, setRpsInput] = useState("2");
  const [budgetInput, setBudgetInput] = useState("0.50");
  const [previewDelayInput, setPreviewDelayInput] = useState("150");

  // Opt-in replay scrubber
  const [replayEvents, setReplayEvents] = useState<TelemetryEvent[]>([]);
  const [replayIndex, setReplayIndex] = useState(0);
  const [replaySessionId, setReplaySessionId] = useState<string | null>(null);
  const [replayPlaying, setReplayPlaying] = useState(false);

  const wsRef = useRef<WebSocket | null>(null);
  const lastFocusPingRef = useRef<number>(0);

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  useEffect(() => {
    if (!replayPlaying || replayEvents.length === 0) return;
    const timer = window.setInterval(() => {
      setReplayIndex((idx) => {
        if (idx + 1 >= replayEvents.length) {
          setReplayPlaying(false);
          return idx;
        }
        return idx + 1;
      });
    }, 300);
    return () => window.clearInterval(timer);
  }, [replayPlaying, replayEvents.length]);

  const connect = useCallback(() => {
    if (!token.trim()) {
      setError("Enter the session token printed by the Reflex server to connect.");
      return;
    }
    setError(null);
    wsRef.current?.close();
    const url = `${wsUrl}${wsUrl.includes("?") ? "&" : "?"}token=${encodeURIComponent(token.trim())}`;
    const ws = new WebSocket(url);
    wsRef.current = ws;

    ws.onopen = () => {
      setConnected(true);
      setError(null);
    };
    ws.onclose = () => setConnected(false);
    ws.onerror = () => setError("WebSocket connection failed. Verify host, port, and session token.");
    ws.onmessage = (msg) => {
      try {
        const data = JSON.parse(msg.data);
        if (data.type === "snapshot") {
          setSnapshot(data as RuntimeSnapshot);
          setEvents(data.recent_events ?? []);
        } else if (data.type === "event" && data.event) {
          setEvents((prev) => appendEventPerCategory(prev, data.event as TelemetryEvent));
        } else if (data.type === "ack" && data.result) {
          if (data.result.ok === false && data.result.error) {
            setError(String(data.result.error));
          } else {
            setNotice("Action applied.");
            window.setTimeout(() => setNotice(null), 1500);
          }
          // Refresh state snapshot via authenticated API after mutating commands
          fetch(`/api/state?token=${encodeURIComponent(token.trim())}`)
            .then((r) => (r.ok ? r.json() : null))
            .then((s) => {
              if (s && s.type === "snapshot") setSnapshot(s as RuntimeSnapshot);
            })
            .catch(() => {});
        }
      } catch {
        setError("Received malformed message from runtime.");
      }
    };
  }, [token, wsUrl]);

  useEffect(() => {
    if (token) connect();
    return () => wsRef.current?.close();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!connected || !token.trim()) return;
    const poll = window.setInterval(() => {
      fetch(`/api/state?token=${encodeURIComponent(token.trim())}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((s) => {
          if (s && s.type === "snapshot") {
            setSnapshot(s as RuntimeSnapshot);
          }
        })
        .catch(() => {});
    }, 1500);
    return () => window.clearInterval(poll);
  }, [connected, token]);

  const sendControl = (action: string, extra: Record<string, unknown> = {}) => {
    if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      setError("Not connected to runtime.");
      return;
    }
    setError(null);
    wsRef.current.send(JSON.stringify({ action, ...extra }));
  };

  const loadReplay = async (sessionId: string) => {
    try {
      const resp = await fetch(
        `/api/replay/${encodeURIComponent(sessionId)}?token=${encodeURIComponent(token.trim())}`
      );
      if (!resp.ok) {
        setError(`Could not load recording ${sessionId} (${resp.status}).`);
        return;
      }
      const data = await resp.json();
      setReplaySessionId(sessionId);
      setReplayEvents((data.events ?? []) as TelemetryEvent[]);
      setReplayIndex(0);
      setReplayPlaying(false);
    } catch {
      setError("Failed to fetch replay recording.");
    }
  };

  const visibleEvents = filterEventsByCategory(events, filterCategory);
  const eventCounts = events.reduce<Record<string, number>>((acc, evt) => {
    acc[evt.category] = (acc[evt.category] ?? 0) + 1;
    return acc;
  }, {});
  const currentReplayEvent = replayEvents[replayIndex] ?? null;

  const submitCommand = () => {
    const text = commandInput.trim();
    if (!connected || !text) return;
    sendControl("typed_command", { text });
    setCommandInput("");
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span>Reflex</span>
          <span className={`badge ${connected ? stateBadgeClass(snapshot?.state) : "danger"}`}>
            {connected ? snapshot?.state ?? "CONNECTED" : "DISCONNECTED"}
          </span>
          {snapshot?.metrics.simulated && <span className="badge sim">SIMULATED DATA</span>}
        </div>
        <div className="row">
          <button className="btn" onClick={() => setTheme(theme === "dark" ? "light" : "dark")}>
            {theme === "dark" ? "Light" : "Dark"}
          </button>
          <button className="btn" disabled={!connected} onClick={() => sendControl("pause")}>
            Pause
          </button>
          <button className="btn primary" disabled={!connected} onClick={() => sendControl("resume")}>
            Resume
          </button>
          <button className="btn danger" disabled={!connected} onClick={() => sendControl("stop")}>
            Emergency Stop
          </button>
        </div>
      </header>

      {error && <div className="error-banner">{error}</div>}
      {notice && <div className="badge ok" style={{ marginBottom: 12 }}>{notice}</div>}

      {!connected && (
        <div className="card">
          <h3>Connect to Local Loopback Runtime</h3>
          <div className="row">
            <input
              className="input mono"
              value={wsUrl}
              onChange={(e) => setWsUrl(e.target.value)}
              placeholder="ws://127.0.0.1:8765/ws"
            />
            <input
              className="input mono"
              type="password"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Session token"
            />
            <button className="btn primary" onClick={connect}>Connect</button>
          </div>
        </div>
      )}

      <nav className="tabs">
        {(["session", "tasks", "performance", "timeline", "recipes", "settings"] as Tab[]).map((t) => (
          <button key={t} className={`tab ${tab === t ? "active" : ""}`} onClick={() => setTab(t)}>
            {t.charAt(0).toUpperCase() + t.slice(1)}
          </button>
        ))}
      </nav>

      {tab === "session" && (
        <>
          <div className="grid">
            <div className="card">
              <div className="metric-label">Capture FPS</div>
              <div className="metric-value">{snapshot ? snapshot.metrics.capture_fps.toFixed(1) : "—"}</div>
            </div>
            <div className="card">
              <div className="metric-label">Screen / Intent Rev</div>
              <div className="metric-value">
                {snapshot ? `${snapshot.screen_revision} / ${snapshot.intent_revision}` : "—"}
              </div>
            </div>
            <div className="card">
              <div className="metric-label">Model Calls</div>
              <div className="metric-value">{snapshot?.metrics.counters.model_calls ?? "—"}</div>
            </div>
            <div className="card">
              <div className="metric-label">Stale Rejected</div>
              <div className="metric-value">{snapshot?.metrics.counters.stale_proposals_rejected ?? "—"}</div>
            </div>
          </div>

          <div className="card">
            <h3>Live Instruction & Controls</h3>
            <p className="mono">{snapshot?.current_instruction || "No active instruction."}</p>
            <div className="row" style={{ marginBottom: 10 }}>
              <span className="badge">Window: {snapshot?.active_window_title ?? "None"}</span>
              <span className="badge">Mic: {muted ? "Muted" : "Ready"}</span>
              <span className="badge">Recording: {snapshot?.recording_active ? "Active" : "Off"}</span>
              <span className={`badge ${turnStatusBadgeClass(snapshot?.turn_status?.status)}`}>
                Turn: {snapshot?.turn_status?.status ?? "idle"}
              </span>
            </div>
            {snapshot?.turn_status && (
              <div
                style={{
                  marginBottom: 12,
                  padding: "8px 10px",
                  borderRadius: 6,
                  background: "rgba(128,128,128,0.10)",
                  fontSize: 12,
                }}
              >
                <div className="mono"><strong>{snapshot.turn_status.message}</strong></div>
                {snapshot.turn_status.last_proposal && (
                  <div className="mono" style={{ marginTop: 4, opacity: 0.9 }}>
                    Last proposal: {snapshot.turn_status.last_proposal.action} —{" "}
                    {snapshot.turn_status.last_proposal.target}
                    {snapshot.turn_status.last_proposal.x !== null &&
                    snapshot.turn_status.last_proposal.y !== null
                      ? ` (${snapshot.turn_status.last_proposal.x}, ${snapshot.turn_status.last_proposal.y})`
                      : ""}
                  </div>
                )}
                {snapshot.turn_status.last_outcome && (
                  <div className="mono" style={{ marginTop: 4, opacity: 0.85 }}>
                    Outcome: {snapshot.turn_status.last_outcome}
                  </div>
                )}
                {snapshot.turn_status.last_error && (
                  <div className="mono" style={{ marginTop: 4, color: "#ef4444" }}>
                    Error: {snapshot.turn_status.last_error}
                  </div>
                )}
              </div>
            )}
            <div className="row">
              <input
                className="input"
                value={commandInput}
                onChange={(e) => setCommandInput(e.target.value)}
                onFocus={() => {
                  lastFocusPingRef.current = Date.now();
                  if (connected) sendControl("ui_focus", { active: true });
                }}
                onBlur={() => {
                  if (connected) sendControl("ui_focus", { active: false });
                }}
                onKeyDown={(e) => {
                  if (connected && Date.now() - lastFocusPingRef.current > 3000) {
                    lastFocusPingRef.current = Date.now();
                    sendControl("ui_focus", { active: true });
                  }
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    submitCommand();
                  }
                }}
                placeholder="Type an instruction (uses same intent pipeline as voice)"
              />
              <button
                className="btn primary"
                disabled={!connected || !commandInput.trim()}
                onMouseDown={() => {
                  if (connected) sendControl("ui_focus", { active: true });
                }}
                onClick={submitCommand}
              >
                Send
              </button>
              <button
                className="btn"
                disabled={!connected}
                onClick={() => {
                  const next = !muted;
                  setMuted(next);
                  sendControl("mute", { muted: next });
                }}
              >
                {muted ? "Unmute Mic" : "Mute Mic"}
              </button>
            </div>
          </div>
        </>
      )}

      {tab === "tasks" && (
        <>
          <div className="card">
            <h3>Pending Approvals</h3>
            {!snapshot?.approvals?.length ? (
              <div className="empty">No consequential actions awaiting approval.</div>
            ) : (
              <table>
                <thead><tr><th>Action</th><th>Target</th><th>Rule / Reason</th><th>Expires</th><th>Decision</th></tr></thead>
                <tbody>
                  {snapshot.approvals.map((a) => (
                    <tr key={a.approval_id}>
                      <td className="mono">{a.action}</td>
                      <td>{a.target}</td>
                      <td><span className="badge warn">{a.rule_id}</span> {a.reason}</td>
                      <td className="mono">{a.expires_in_s.toFixed(0)}s</td>
                      <td className="row">
                        <button className="btn primary" onClick={() => sendControl("approve", { approval_id: a.approval_id })}>
                          Approve
                        </button>
                        <button className="btn danger" onClick={() => sendControl("deny", { approval_id: a.approval_id })}>
                          Deny
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="card">
            <h3>Active Task Checkpoint</h3>
            {!snapshot?.checkpoint ? (
              <div className="empty">No active checkpointed task.</div>
            ) : (
              <>
                <p><strong>{snapshot.checkpoint.goal}</strong> ({snapshot.checkpoint.status})</p>
                <table>
                  <thead><tr><th>Step</th><th>Status</th><th>Observed Evidence</th></tr></thead>
                  <tbody>
                    {snapshot.checkpoint.steps.map((s) => (
                      <tr key={s.step_id}>
                        <td>{s.description}</td>
                        <td><span className="badge">{s.status}</span></td>
                        <td className="mono">{s.evidence ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            )}
          </div>
        </>
      )}

      {tab === "performance" && (
        <div className="grid">
          {[
            ["First Action (p50)", fmtMs(snapshot?.metrics.latencies.first_action_ms?.p50)],
            ["First Action (p95)", fmtMs(snapshot?.metrics.latencies.first_action_ms?.p95)],
            ["Inference (p50)", fmtMs(snapshot?.metrics.latencies.inference_ms?.p50)],
            ["Interruption (p95)", fmtMs(snapshot?.metrics.latencies.speech_onset_to_pause_ms?.p95)],
            ["Validation (p95)", fmtMs(snapshot?.metrics.latencies.validation_ms?.p95)],
            ["Frames Dropped", String(snapshot?.metrics.counters.frames_dropped ?? "—")],
            ["Tokens (In / Out)", snapshot ? `${snapshot.metrics.counters.tokens_input ?? 0} / ${snapshot.metrics.counters.tokens_output ?? 0}` : "—"],
            ["Estimated Cost", fmtCost(snapshot?.metrics.estimated_cost_usd)],
          ].map(([label, val]) => (
            <div className="card" key={label}>
              <div className="metric-label">{label}</div>
              <div className="metric-value">{val}</div>
            </div>
          ))}
        </div>
      )}

      {tab === "timeline" && (
        <div className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>Event Timeline</h3>
            <div className="row">
              {["all", "state", "perception", "voice", "scheduler", "inference", "validation", "execution", "task"].map((cat) => (
                <button key={cat} className={`tab ${filterCategory === cat ? "active" : ""}`} onClick={() => setFilterCategory(cat)}>
                  {cat === "all" ? `all (${events.length})` : `${cat} (${eventCounts[cat] ?? 0})`}
                </button>
              ))}
            </div>
          </div>
          {visibleEvents.length === 0 ? (
            <div className="empty">No events recorded yet.</div>
          ) : (
            <table>
              <thead><tr><th>Category</th><th>Event</th><th>Rev (S/I)</th><th>Details</th></tr></thead>
              <tbody>
                {visibleEvents.slice().reverse().slice(0, 80).map((evt) => (
                  <tr key={evt.event_id}>
                    <td><span className="badge">{evt.category}</span></td>
                    <td className="mono">{evt.event_type}</td>
                    <td className="mono">{evt.screen_revision ?? "—"} / {evt.intent_revision ?? "—"}</td>
                    <td className="mono">{JSON.stringify(evt.payload)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      {tab === "recipes" && (
        <>
          <div className="card">
            <h3>Create / Update Local Recipe</h3>
            <div className="row" style={{ marginBottom: 8 }}>
              <input className="input" value={recipeName} onChange={(e) => setRecipeName(e.target.value)} placeholder="Recipe name (e.g. start_project)" />
              <input className="input" value={recipePrecond} onChange={(e) => setRecipePrecond(e.target.value)} placeholder="Precondition" />
            </div>
            <div className="row">
              <input className="input" value={recipeStepAction} onChange={(e) => setRecipeStepAction(e.target.value)} placeholder="Step action" />
              <input className="input" value={recipeStepDesc} onChange={(e) => setRecipeStepDesc(e.target.value)} placeholder="Step description" />
              <label className="row" style={{ fontSize: 12 }}>
                <input type="checkbox" checked={recipeApproved} onChange={(e) => setRecipeApproved(e.target.checked)} />
                Approve now
              </label>
              <button
                className="btn primary"
                disabled={!connected || !recipeName.trim()}
                onClick={() => {
                  sendControl("recipe_save", {
                    name: recipeName.trim(),
                    preconditions: recipePrecond.trim() ? [recipePrecond.trim()] : [],
                    steps: [{ step_id: "s1", action: recipeStepAction.trim(), description: recipeStepDesc.trim(), parameters: {} }],
                    approved: recipeApproved,
                  });
                  setRecipeName("");
                }}
              >
                Save Recipe
              </button>
            </div>
          </div>

          <div className="card">
            <h3>Saved Local Recipes</h3>
            {!snapshot?.recipes?.length ? (
              <div className="empty">No saved recipes yet.</div>
            ) : (
              <table>
                <thead><tr><th>Name</th><th>Approved</th><th>Steps</th><th>Actions</th></tr></thead>
                <tbody>
                  {snapshot.recipes.map((r) => (
                    <tr key={r.recipe_id}>
                      <td><strong>{r.name}</strong></td>
                      <td><span className={`badge ${r.approved ? "ok" : "warn"}`}>{r.approved ? "approved" : "pending"}</span></td>
                      <td>{r.steps.length}</td>
                      <td className="row">
                        <button className="btn primary" disabled={!r.approved} onClick={() => sendControl("recipe_run", { recipe_id: r.recipe_id })}>
                          Run
                        </button>
                        <button className="btn" onClick={() => sendControl("recipe_approve", { recipe_id: r.recipe_id, approved: !r.approved })}>
                          {r.approved ? "Revoke" : "Approve"}
                        </button>
                        <button className="btn danger" onClick={() => sendControl("recipe_delete", { recipe_id: r.recipe_id })}>
                          Delete
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </>
      )}

      {tab === "settings" && (
        <>
          <div className="card">
            <h3>Live Runtime Controls</h3>
            <div className="row">
              <label className="metric-label">Target FPS <input className="input" style={{ width: 70, minWidth: 70 }} value={fpsInput} onChange={(e) => setFpsInput(e.target.value)} /></label>
              <label className="metric-label">Max RPS <input className="input" style={{ width: 70, minWidth: 70 }} value={rpsInput} onChange={(e) => setRpsInput(e.target.value)} /></label>
              <label className="metric-label">Task Budget ($) <input className="input" style={{ width: 80, minWidth: 80 }} value={budgetInput} onChange={(e) => setBudgetInput(e.target.value)} /></label>
              <label className="metric-label">Preview Delay (ms) <input className="input" style={{ width: 80, minWidth: 80 }} value={previewDelayInput} onChange={(e) => setPreviewDelayInput(e.target.value)} /></label>
              <button
                className="btn primary"
                disabled={!connected}
                onClick={() =>
                  sendControl("settings_update", {
                    updates: {
                      target_fps: Number(fpsInput),
                      max_inference_rps: Number(rpsInput),
                      per_task_budget_usd: Number(budgetInput),
                      preview_delay_ms: Number(previewDelayInput),
                    },
                  })
                }
              >
                Apply Settings
              </button>
            </div>
          </div>

          <div className="card">
            <h3>Opt-in Local Replay Recording & Scrubber</h3>
            <div className="row" style={{ marginBottom: 10 }}>
              <button className="btn primary" disabled={!connected || snapshot?.recording_active} onClick={() => sendControl("recording_start")}>
                Start Recording
              </button>
              <button className="btn" disabled={!connected || !snapshot?.recording_active} onClick={() => sendControl("recording_stop")}>
                Stop Recording
              </button>
              <span className="metric-label">Raw screenshots & audio are excluded by default.</span>
            </div>
            {snapshot?.recordings?.length ? (
              <table>
                <thead><tr><th>Session</th><th>Size</th><th>Actions</th></tr></thead>
                <tbody>
                  {snapshot.recordings.map((rec) => (
                    <tr key={rec.session_id}>
                      <td className="mono">{rec.filename}</td>
                      <td>{rec.size_bytes} B</td>
                      <td className="row">
                        <button className="btn" onClick={() => loadReplay(rec.session_id)}>Load Replay</button>
                        <button className="btn danger" onClick={() => sendControl("recording_delete", { session_id: rec.session_id })}>
                          Delete
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="empty">No saved recordings.</div>
            )}

            {replayEvents.length > 0 && (
              <div style={{ marginTop: 12 }}>
                <div className="row">
                  <span className="badge sim">REPLAY: {replaySessionId}</span>
                  <button className="btn" onClick={() => setReplayPlaying((p) => !p)}>
                    {replayPlaying ? "Pause" : "Play"}
                  </button>
                  <input
                    type="range"
                    min={0}
                    max={Math.max(0, replayEvents.length - 1)}
                    value={replayIndex}
                    onChange={(e) => setReplayIndex(Number(e.target.value))}
                    style={{ flex: 1 }}
                  />
                  <span className="mono">{replayIndex + 1} / {replayEvents.length}</span>
                </div>
                {currentReplayEvent && (
                  <pre className="mono">{JSON.stringify(currentReplayEvent, null, 2)}</pre>
                )}
              </div>
            )}
          </div>

          <div className="card">
            <h3>Redacted Runtime Configuration</h3>
            <pre className="mono">{JSON.stringify(snapshot?.settings ?? {}, null, 2)}</pre>
          </div>
        </>
      )}
    </div>
  );
}
