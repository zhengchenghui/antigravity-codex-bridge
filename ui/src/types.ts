export interface CheckItem {
  argv: string[];
  timeout_seconds: number;
}

export interface ProjectItem {
  project_id: string;
  root_dir: string;
  root_exists: boolean;
  ignore_patterns: string[];
  prep_commands: string[][];
  required_checks: string[];
  checks: Record<string, CheckItem>;
  codex_model?: string | null;
  reasoning_effort?: string | null;
  timeout_seconds?: number | null;
  custom_instructions?: string | null;
}

export interface UsageData {
  input_tokens?: number;
  cached_input_tokens?: number;
  output_tokens?: number;
}

export interface LiveStepItem {
  kind: "status" | "file_change" | "command" | "reasoning" | "message" | "warning";
  completed?: boolean;
  category?: string;
  paths?: string[];
  command?: string;
  exit_code?: number | null;
  summary: string;
  elapsed_s?: number;
}

export interface ContextWindowInfo {
  used_tokens: number;
  context_window: number;
  used_percent: number;
}

export interface JobTelemetry {
  mode?: "write" | "read_only";
  phase_timings?: {
    prep_s?: number;
    codex_s?: number;
    ttft_s?: number | null;
    verify_s?: number;
  };
  live_steps?: LiveStepItem[];
  tool_mix?: Record<string, number>;
  warnings?: string[];
  context_window?: ContextWindowInfo | null;
  cache_miss_anomaly?: boolean;
}

export interface QuotaCalibration {
  estimate_tokens: number | null;
  estimate_usd: number | null;
  remaining_tokens: number | null;
  remaining_usd: number | null;
  confidence: "high" | "medium" | "low";
  clean_drop_pct?: number;
  external_drops?: number;
}

export interface EventItem {
  job_id: string;
  task_id: string;
  project_id: string;
  round_index: number;
  status: string;
  phase: string | null;
  phase_detail: string | null;
  step_count: number;
  last_event_at: string | null;
  has_thread: boolean;
  verification_checks: VerificationCheck[] | null;
  verification_status: string | null;
  model_used: string;
  reasoning_effort: string;
  elapsed_seconds: number | null;
  usage: UsageData | null;
  telemetry?: JobTelemetry | null;
  mode?: "write" | "read_only";
  cache_hit_rate: number | null;
  cost_usd: number;
  saved_usd: number;
  error_code: string | null;
  error_message: string | null;
  summary: string | null;
  snapshot_id: string | null;
  changes_counts: {
    added: number;
    modified: number;
    deleted: number;
    out_of_scope: number;
  } | null;
  changed_files?: string[];
  applied_at: string | null;
  rolled_back_at: string | null;
  can_rollback: boolean;
  workspace_exists: boolean;
  started_at: string | null;
  updated_at: string | null;
  finished_at: string | null;
}

export interface QuotaWindow {
  used_percent: number;
  remaining_percent?: number;
  window_minutes: number | null;
  resets_at: number | null;
  is_stale: boolean;
  curve?: Array<[number, number]>;
  burn_pct_per_hour?: number | null;
  eta_seconds?: number | null;
  will_last_until_reset?: boolean | null;
  calibration?: QuotaCalibration | null;
}

export interface AntigravityBucket {
  bucket_id: string;
  window: "5h" | "weekly";
  window_minutes: number;
  remaining_percent: number;
  used_percent: number;
  resets_at: number | null;
  is_stale: boolean;
  curve: Array<[number, number]>;
  observed_requests?: number | null;
  observed_tokens?: number | null;
  observed_cost?: number | null;
  calibration?: QuotaCalibration | null;
  burn_pct_per_hour?: number | null;
  eta_seconds?: number | null;
  will_last_until_reset?: boolean | null;
}

export interface AntigravityGroup {
  key: string;
  display_name: string;
  short_name: string;
  primary: AntigravityBucket | null;
  secondary: AntigravityBucket | null;
}

export interface AntigravityAccountSnapshot {
  email: string;
  observed_at: string;
  observed_at_ms: number;
  plan_label?: string | null;
  plan_source?: "snapshot" | "inferred" | null;
  groups: AntigravityGroup[];
}

export interface AntigravitySnapshot {
  available: boolean;
  optional_missing?: boolean;
  from_mirror?: boolean;
  mirror_note?: string;
  source?: string;
  source_file?: string;
  reason?: string;
  observed_at?: string;
  observed_at_ms?: number;
  active_email?: string;
  accounts: AntigravityAccountSnapshot[];
  groups: AntigravityGroup[];
  fx_cache?: { usd_to_cny: number; updated_at?: string | null; source?: string } | null;
}

export interface RollingBucket {
  requests: number;
  completed: number;
  failed: number;
  input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  saved_usd: number;
}

export interface AvailableModel {
  slug: string;
  display_name: string;
  description: string;
  default_reasoning_level: string;
  efforts: string[];
}

export interface PriceRate {
  input: number;
  cached_input: number;
  output: number;
}

export interface GitStateInfo {
  is_git: boolean;
  branch: string | null;
  hazards: string[];
  warning: string;
}

export interface ModelEffortStat {
  model: string;
  effort: string;
  requests: number;
  completed: number;
  failed: number;
  success_rate: number;
  total_tokens: number;
  total_cost_usd: number;
  avg_cost_usd: number;
  saved_usd: number;
  cache_hit_rate: number | null;
  p50_latency_s: number | null;
  p90_latency_s: number | null;
  clean_tps: number | null;
  avg_steps: number;
}

export interface AntigravityModelStat {
  model: string;
  display_name: string;
  requests: number;
  completed: number;
  failed: number;
  input_tokens: number;
  fresh_input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
  saved_usd: number;
  avg_cost_usd: number;
  avg_tps: number | null;
  p50_latency_s: number | null;
}

export interface AntigravityProjectStat {
  project_id: string;
  requests: number;
  tokens: number;
  cost_usd: number;
  saved_usd: number;
}

export interface AntigravityRangeUsage {
  start_ms: number;
  end_ms: number;
  requests: number;
  completed: number;
  failed: number;
  input_tokens: number;
  fresh_input_tokens: number;
  cached_input_tokens: number;
  output_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
  saved_usd: number;
  avg_cost_usd: number;
  avg_tps: number | null;
  avg_duration_s: number | null;
  bins: {
    requests: number[];
    tokens: number[];
    cost_usd: number[];
  };
  models: AntigravityModelStat[];
  projects: AntigravityProjectStat[];
  heatmap: Array<[number, number, number, number, number]>;
  hourly_rhythm: Array<{ hour: number; requests: number; tokens: number; cost_usd: number }>;
}

export interface AntigravityLocalPoolWindow {
  requests: number;
  total_tokens: number;
  cache_hit_rate: number;
  cost_usd: number;
  saved_usd: number;
}

export interface AntigravityLocalPoolSummary {
  label: string;
  h5: AntigravityLocalPoolWindow;
  d7: AntigravityLocalPoolWindow;
}

export interface AntigravityUsageAnalytics {
  available: boolean;
  optional_missing?: boolean;
  source?: string;
  source_file?: string;
  total_entries?: number;
  latest_timestamp_ms?: number;
  pricing_source?: string | null;
  pricing_checked_at?: string | null;
  inferred_plan_label?: string | null;
  prev_7d?: {
    requests: number;
    tokens: number;
    cost_usd: number;
    saved_usd: number;
  };
  wow_deltas?: {
    requests_pct: number | null;
    tokens_pct: number | null;
    cost_pct: number | null;
    saved_pct: number | null;
  };
  local_pools?: Record<string, AntigravityLocalPoolSummary>;
  ranges: Record<string, AntigravityRangeUsage>;
}

export interface AnalyticsData {
  wow_deltas: {
    requests_pct: number | null;
    tokens_pct: number | null;
    cost_pct: number | null;
    saved_pct: number | null;
    success_pp: number | null;
  };
  project_strips: Record<string, Array<{ job_id: string; status: string; started_at: string | null; elapsed_seconds: number | null }>>;
  model_effort_stats: ModelEffortStat[];
  error_taxonomy: Array<{ error_code: string; count: number; last_seen: string | null; sample_message: string }>;
  tool_mix: Record<string, number>;
  hourly_rhythm: Array<{ hour: number; requests: number; tokens: number; cost_usd: number }>;
  cache_anomalies: { count: number; recent_job_ids: string[] };
  delivery_roi: {
    total_tasks: number;
    applied_tasks: number;
    rolled_back_tasks: number;
    apply_rate_pct: number | null;
    rollback_rate_pct: number;
    first_pass_verify_rate_pct: number | null;
    total_saved_usd: number;
  };
  file_hotspots: Array<{ rel_path: string; touches: number; projects: string[] }>;
  git_state: Record<string, GitStateInfo>;
  antigravity_usage?: AntigravityUsageAnalytics;
  codex_prev_7d?: {
    requests: number;
    tokens: number;
    cost_usd: number;
    saved_usd: number;
  };
}

export interface DashboardState {
  ok: boolean;
  config_path: string;
  data_dir: string;
  settings: {
    codex_exe: string;
    codex_exists: boolean;
    codex_effective_exe?: string | null;
    codex_fallback?: boolean;
    codex_model: string;
    reasoning_effort: string;
    ignore_user_config: boolean;
    default_wait_seconds: number;
    max_wait_seconds: number;
    default_job_timeout_seconds: number;
    max_result_bytes: number;
    auto_use_active_workspace: boolean;
    idle_timeout_seconds: number;
    max_retained_tasks: number;
    max_retained_backups: number;
    sound_enabled: boolean;
    motion_enabled?: boolean;
    currency?: string;
    fx_rate_cny?: number;
    allow_model_override?: boolean;
    max_reasoning_effort?: string;
    antigravity_plan_tier?: string;
  };
  storage: StorageStats;
  available_models: AvailableModel[];
  pricing: {
    defaults: Record<string, PriceRate>;
    overrides: Record<string, PriceRate>;
    effective: Record<string, PriceRate>;
  };
  quota: {
    codex_snapshot: {
      available: boolean;
      reason?: string;
      source_file?: string;
      source_timestamp?: string;
      plan_type?: string | null;
      primary?: QuotaWindow | null;
      secondary?: QuotaWindow | null;
      credits?: { has_credits: boolean; unlimited: boolean; balance: string | null } | null;
      estimated_runs_by_effort?: Record<string, number>;
      estimated_basis?: "calibrated" | "heuristic";
    };
    antigravity_snapshot?: AntigravitySnapshot;
    bridge_rolling_5h: RollingBucket;
    bridge_rolling_7d: RollingBucket;
    bridge_all_time: RollingBucket;
  };
  analytics?: AnalyticsData;
  projects: ProjectItem[];
  quarantines: Array<{ project_id: string; reason: string; job_id: string; created_at: string }>;
  quarantined_project_ids: string[];
  events: EventItem[];
  stats: {
    project_count: number;
    task_count: number;
    active_count: number;
    quarantine_count: number;
    overall_cache_hit_rate: number | null;
  };
}

export type TabName = "overview" | "events" | "quota" | "settings";
export type SettingsSubTab = "workspace" | "engine" | "safety" | "health";
export type RangeFilter = "quota_cycle" | "7d" | "30d" | "all";
export type MetricMode = "tokens" | "requests" | "cost";
export type OverviewEngineFilter = "all" | "codex" | "agy";
export type EventFilter = "all" | "running" | "pending_apply" | "completed" | "failed" | "cache_anomaly" | "cancelled";

export interface CustomSelectOpt {
  value: string;
  label: string;
  sub?: string;
}

export interface DetectedCheckSpec {
  check_id: string;
  label: string;
  argv: string[];
  timeout_seconds: number;
}

export interface DetectedProfile {
  root_dir: string;
  stacks: string[];
  venv_python: string | null;
  recommended_checks: DetectedCheckSpec[];
  recommended_ignore_preset: string;
}

export interface ProjectEditorDraft {
  isNew: boolean;
  project_id: string;
  root_dir: string;
  original?: ProjectItem;
  checkPreset: string;
  ignorePreset: string;
  prepPreset: string;
  ignore_patterns_text: string;
  prep_commands_json: string;
  required_checks_text: string;
  checks_rows: Array<{ id: string; cmd: string; timeout: number }>;
  detectedProfile?: DetectedProfile | null;
  detectBusy?: boolean;
  codex_model: string;
  reasoning_effort: string;
  timeout_seconds: string;
  custom_instructions: string;
}

export interface VerificationCheck {
  check_id: string;
  status: string;
  exit_code: number | null;
  output_tail?: string | null;
}

export type JobProgress = Pick<EventItem, "job_id" | "task_id" | "round_index" | "status" | "phase" |
  "phase_detail" | "step_count" | "last_event_at" | "started_at" | "updated_at" |
  "elapsed_seconds" | "verification_checks">;

export interface RoundBrief extends JobProgress {
  model_used?: string;
  reasoning_effort?: string;
  telemetry?: JobTelemetry | null;
  changes_counts?: {
    added: number;
    modified: number;
    deleted: number;
    out_of_scope: number;
  } | null;
  cache_hit_rate?: number | null;
  summary?: string | null;
  error_code?: string | null;
  error_message?: string | null;
}

export interface DiffEntry {
  entry_id: string;
  rel_path: string;
  change_type: "added" | "modified" | "deleted";
  in_scope: boolean;
  is_binary: boolean;
  additions: number;
  deletions: number;
  diff: string;
  truncated: boolean;
  source_uri: string | null;
}

export interface TaskDetail {
  ok: true;
  task: {
    task_id: string;
    project_id?: string;
    thread_id: string | null;
    workspace_dir: string;
    baseline_hash?: string;
    mode?: "write" | "read_only";
    applied_at?: string | null;
    rolled_back_at?: string | null;
    can_rollback?: boolean;
    created_at?: string;
  };
  rounds: RoundBrief[];
  entries?: DiffEntry[];
  verification?: { status?: string; checks?: VerificationCheck[] } | null;
  latest_result: { diff_preview?: string; codex_stderr_tail?: string; codex_jsonl_tail?: string; truncated?: boolean; telemetry?: JobTelemetry | null } | null;
  result?: { diff_preview?: string; codex_stderr_tail?: string; codex_jsonl_tail?: string; truncated?: boolean; telemetry?: JobTelemetry | null } | null;
}

export interface BackupHistoryItem {
  history_id: string;
  project_id: string;
  task_id: string;
  job_id: string;
  snapshot_id: string;
  backup_dir: string;
  applied_files: string[];
  partial: boolean;
  summary: string | null;
  applied_at: string;
  rolled_back_at: string | null;
  available: boolean;
  can_rollback: boolean;
  rolled_back_paths: string[];
  remaining_paths: string[];
}

export interface QuickDispatchDraft {
  project_id: string;
  mode: "write" | "read_only";
  goal: string;
  acceptance_criteria: string;
  model: string;
  reasoning_effort: string;
  timeout_seconds: string;
  error: string;
}

export interface BurnCurveModalState {
  title: string;
  subtitle: string;
  usedPercent: number;
  remainingPercent: number;
  resetsAt: number | null;
  isStale: boolean;
  burnPctPerHour: number | null;
  etaSeconds: number | null;
  willLastUntilReset: boolean | null;
  curve: Array<[number, number]>;
  calibration?: QuotaCalibration | null;
}

export interface BackupDrawerState {
  projectId: string;
  backups: BackupHistoryItem[];
  selectedByHistory: Record<string, string[]>;
}

export interface ConfirmModalDraft {
  title: string;
  message: string;
  confirmLabel: string;
  danger?: boolean;
  conflictPaths?: string[];
  onConfirm: (force?: boolean) => Promise<void>;
}

export interface EventTimeWindow {
  label: string;
  startMs: number;
  endMs: number;
}

export interface StorageStats {
  tasks_bytes: number;
  backups_bytes: number;
  logs_bytes: number;
  total_bytes: number;
  task_sandbox_count: number;
  reclaimable_sandbox_count: number;
  backup_count: number;
}

export type CleanupMode = "applied" | "all_inactive" | "prune_policy";
export type HealthStatus = "ok" | "warn" | "error";
export type HealthCheckId = "codex_exe" | "codex_login" | "windows_sandbox" | "data_dir_rw" | "projects_integrity";

export interface HealthReport {
  ok: true;
  overall: HealthStatus;
  checked_at: string;
  checks: Array<{
    check_id: HealthCheckId;
    status: HealthStatus;
    message: string;
    invalid_projects?: string[];
  }>;
}

export interface ContinueDraft {
  taskId: string;
  projectId: string;
  feedback: string;
  model: string;
  effort: string;
  error: string;
}

