export interface LatencySummary {
  count: number;
  p50: number | null;
  p95: number | null;
  p99: number | null;
}

export interface MetricsSnapshot {
  simulated: boolean;
  capture_fps: number;
  estimated_cost_usd: number;
  counters: Record<string, number>;
  latencies: Record<string, LatencySummary>;
}

export interface TaskStep {
  step_id: string;
  description: string;
  status: string;
  evidence: string | null;
}

export interface TaskCheckpoint {
  task_id: string;
  goal: string;
  intent_revision: number;
  status: string;
  steps: TaskStep[];
}

export interface ApprovalItem {
  approval_id: string;
  request_id: string;
  action: string;
  target: string;
  reason: string;
  rule_id: string;
  expires_in_s: number;
}

export interface RecipeItem {
  recipe_id: string;
  name: string;
  preconditions: string[];
  allowed_apps: string[];
  approved: boolean;
  on_mismatch: string;
  steps: { step_id: string; action: string; description: string }[];
}

export interface TelemetryEvent {
  event_id: string;
  event_type: string;
  category: string;
  severity: string;
  monotonic_ns: number;
  intent_revision: number | null;
  screen_revision: number | null;
  simulated: boolean;
  payload: Record<string, unknown>;
}

export interface RecordingItem {
  session_id: string;
  filename: string;
  size_bytes: number;
}

export interface RuntimeSnapshot {
  type: "snapshot";
  state: string;
  paused: boolean;
  stopped: boolean;
  screen_revision: number;
  intent_revision: number;
  active_window_title: string | null;
  current_instruction: string;
  metrics: MetricsSnapshot;
  checkpoint: TaskCheckpoint | null;
  approvals: ApprovalItem[];
  recipes: RecipeItem[];
  recordings: RecordingItem[];
  recording_active: boolean;
  recent_events: TelemetryEvent[];
  settings: Record<string, Record<string, unknown>>;
}
