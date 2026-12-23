export type DecimalValue = string | number;
export type JsonValue = string | number | boolean | null | JsonValue[] | JsonObject;
export interface JsonObject { [key: string]: JsonValue }

export const runStatuses = ["pending", "running", "completed", "failed", "cancelled"] as const;
export const trialStatuses = ["pending", "running", "grading", "succeeded", "failed", "timeout", "cancelled"] as const;
export const runnerTypes = ["mock", "harbor"] as const;
export const spanTypes = ["trial", "turn", "llm_call", "tool_call", "compact_event", "subagent", "verifier"] as const;
export const gradeDimensions = ["outcome", "trajectory", "safety", "efficiency"] as const;
export const caseDiffStatuses = ["regression", "improvement", "unchanged_fail", "unchanged_pass"] as const;
export const runEventTypes = ["snapshot", "trial_updated", "run_updated", "done"] as const;

export type EvalRunStatus = typeof runStatuses[number];
export type TrialStatus = typeof trialStatuses[number];
export type RunnerType = typeof runnerTypes[number];
export type SpanType = typeof spanTypes[number];
export type GradeDimension = typeof gradeDimensions[number];
export type CaseDiffStatus = typeof caseDiffStatuses[number];
export type RunEventType = typeof runEventTypes[number];
export type SpanStatus = "unset" | "ok" | "error";
export type PassMode = "overall" | "outcome";
export const exportFormats = ["json", "csv", "archive"] as const;
export type ExportFormat = typeof exportFormats[number];

export interface HealthResponse {
  status: "ok" | "degraded";
  database: "ok" | "error";
  redis: "ok" | "error";
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface DatasetResponse {
  id: string;
  name: string;
  version: string;
  description: string | null;
  metadata: JsonObject;
  case_count: number;
  created_at: string;
  updated_at: string;
}

export interface EvalRunCreate {
  name: string;
  dataset_id: string;
  runner_type: RunnerType;
  agent_name: string;
  agent_version: string;
  agent_config?: JsonObject;
  k: number;
  max_attempts: number;
  timeout_seconds: number;
  case_ids?: string[] | null;
  metadata?: JsonObject;
}

export interface EvalRunResponse extends Omit<EvalRunCreate, "case_ids"> {
  id: string;
  status: EvalRunStatus;
  agent_config: JsonObject;
  total_trials: number;
  metadata: JsonObject;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface EvalRunCancelResponse {
  run: EvalRunResponse;
  cancelled_pending_trials: number;
}

export interface EvalRunDeleteResponse {
  run_id: string;
  run_name: string;
  status: EvalRunStatus;
  deleted_trials: number;
  deleted_artifact_files: number;
}

export interface TrialResponse {
  id: string;
  run_id: string;
  case_id: string;
  sample_index: number;
  status: TrialStatus;
  attempt: number;
  max_attempts: number;
  lease_owner: string | null;
  lease_expires_at: string | null;
  last_heartbeat_at: string | null;
  artifact_prefix: string;
  exit_code: number | null;
  error_type: string | null;
  error_message: string | null;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cost_usd: DecimalValue;
  turn_count: number;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface RunEvent {
  event_type: RunEventType;
  run_id: string;
  timestamp: string;
  run_status: EvalRunStatus;
  total_trials: number;
  counts: Record<string, number>;
  trial: {
    trial_id: string;
    case_id: string;
    sample_index: number;
    status: TrialStatus;
    attempt: number;
    lease_owner: string | null;
    error_type: string | null;
    duration_ms: number | null;
  } | null;
}

export interface LatencyStats {
  count: number;
  avg_ms: number | null;
  p50_ms: number | null;
  p95_ms: number | null;
  max_ms: number | null;
}

export interface DimensionSummary {
  dimension: GradeDimension;
  graded_trials: number;
  passed_trials: number;
  pass_rate: number;
  avg_score: number;
}

export interface TrialAnalyticsItem {
  trial_id: string;
  sample_index: number;
  status: TrialStatus;
  attempt: number;
  graded: boolean;
  passed: boolean;
  overall_passed: boolean | null;
  outcome_passed: boolean | null;
  has_safety_violation: boolean;
  primary_failure_tag: string | null;
  failure_tags: string[];
  dimension_scores: Partial<Record<GradeDimension, number>>;
  duration_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_hit_rate: number | null;
  cost_usd: DecimalValue;
  turn_count: number;
  error_type: string | null;
}

export interface CaseSummary {
  case_id: string;
  case_external_id: string;
  case_title: string;
  tags: string[];
  total_trials: number;
  completed_trials: number;
  passed_trials: number;
  safety_violation_count: number;
  pass_at_1: number;
  pass_at_k: Record<string, number>;
  pass_pow_k: Record<string, number>;
  avg_cost_usd: DecimalValue;
  avg_duration_ms: number | null;
  avg_turns: number;
  cache_hit_rate: number | null;
  failure_tag_counts: Record<string, number>;
  trials: TrialAnalyticsItem[];
}

export interface RunSummary {
  run_id: string;
  run_name: string;
  dataset_id: string;
  dataset_name: string;
  dataset_version: string;
  status: EvalRunStatus;
  runner_type: RunnerType;
  agent_name: string;
  agent_version: string;
  k: number;
  pass_mode: PassMode;
  is_complete: boolean;
  total_cases: number;
  total_trials: number;
  completed_trials: number;
  graded_trials: number;
  passed_trials: number;
  safety_violation_count: number;
  status_counts: Record<string, number>;
  pass_at_1: number;
  pass_at_k: Record<string, number>;
  pass_pow_k: Record<string, number>;
  outcome_pass_rate: number;
  dimensions: Partial<Record<GradeDimension, DimensionSummary>>;
  failure_tag_counts: Record<string, number>;
  total_input_tokens: number;
  total_output_tokens: number;
  total_cache_read_tokens: number;
  cache_hit_rate: number | null;
  total_cost_usd: DecimalValue;
  avg_cost_usd: DecimalValue;
  avg_turns: number;
  latency: LatencyStats;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  cases: CaseSummary[];
}

interface SpanUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: DecimalValue;
}

export interface TraceSpanNode extends SpanUsage {
  id: string;
  trial_id: string;
  trace_id: string;
  span_id: string;
  parent_span_id: string | null;
  span_type: SpanType;
  name: string;
  status: SpanStatus;
  model: string | null;
  tool_name: string | null;
  started_at: string;
  ended_at: string | null;
  latency_ms: number | null;
  attributes: JsonObject;
  payload_ref: string | null;
  has_payload: boolean;
  children: TraceSpanNode[];
}

export interface TraceSummary extends SpanUsage {
  total_spans: number;
  turn_count: number;
  llm_call_count: number;
  tool_call_count: number;
  compact_event_count: number;
  subagent_count: number;
  verifier_count: number;
  error_span_count: number;
  duration_ms: number;
  cache_hit_rate: number | null;
}

export interface TrialTraceResponse {
  trial_id: string;
  trace_id: string;
  view: "tree" | "flat";
  summary: TraceSummary;
  spans: TraceSpanNode[];
}

export interface SpanPayloadResponse {
  trial_id: string;
  span_id: string;
  span_type: SpanType;
  payload_ref: string | null;
  payload: JsonValue;
}

export interface GradeRecord {
  id: string;
  trial_id: string;
  grader_name: string;
  dimension: GradeDimension;
  passed: boolean;
  score: number;
  failure_tag: string | null;
  reason: string | null;
  details: JsonObject;
  created_at: string;
}

export interface TrialGradesResponse {
  trial_id: string;
  graded: boolean;
  overall_passed: boolean | null;
  dimension_scores: Partial<Record<GradeDimension, number>>;
  primary_failure_tag: string | null;
  failure_tags: string[];
  evidence_span_ids: string[];
  attribution_reason: string | null;
  grades: GradeRecord[];
}

export interface TrialRegradeRequest {
  grader_config?: JsonObject | null;
}

export interface MetricInterval {
  point_estimate: number;
  ci_low: number;
  ci_high: number;
  confidence: number;
  sample_size: number;
  is_significant: boolean;
}

export interface MetricDiff {
  baseline: number | null;
  candidate: number | null;
  delta: number | null;
  relative_delta_pct: number | null;
  ci: MetricInterval | null;
}

export interface FailureTagDiffItem {
  tag: string;
  baseline_count: number;
  candidate_count: number;
  delta: number;
}

export interface CaseDiffItem {
  case_external_id: string;
  case_title: string;
  tags: string[];
  status: CaseDiffStatus;
  baseline_case_id: string;
  candidate_case_id: string;
  baseline_pass_rate: number;
  candidate_pass_rate: number;
  delta_pass_rate: number;
  baseline_passed_trials: number;
  baseline_total_trials: number;
  candidate_passed_trials: number;
  candidate_total_trials: number;
  baseline_safety_violations: number;
  candidate_safety_violations: number;
  new_safety_violation: boolean;
  baseline_avg_cost_usd: DecimalValue;
  candidate_avg_cost_usd: DecimalValue;
  delta_avg_cost_usd: DecimalValue;
  baseline_avg_duration_ms: number | null;
  candidate_avg_duration_ms: number | null;
  delta_avg_duration_ms: number | null;
  baseline_cache_hit_rate: number | null;
  candidate_cache_hit_rate: number | null;
  baseline_failure_tags: string[];
  candidate_failure_tags: string[];
  baseline_trial_id: string | null;
  candidate_trial_id: string | null;
}

export interface RunDiffReport {
  baseline_run_id: string;
  candidate_run_id: string;
  baseline_label: string;
  candidate_label: string;
  pass_mode: PassMode;
  effective_k: number;
  matched_case_count: number;
  baseline_only_cases: string[];
  candidate_only_cases: string[];
  baseline_is_complete: boolean;
  candidate_is_complete: boolean;
  low_sample_warning: boolean;
  bootstrap_samples: number;
  confidence: number;
  seed: number;
  regression_count: number;
  improvement_count: number;
  unchanged_pass_count: number;
  unchanged_fail_count: number;
  new_safety_violation_trials: number;
  pass_at_1: MetricDiff;
  pass_at_k: MetricDiff;
  pass_pow_k: MetricDiff;
  avg_cost_usd: MetricDiff;
  avg_duration_ms: MetricDiff;
  cache_hit_rate: MetricDiff;
  failure_tag_diffs: FailureTagDiffItem[];
  cases: CaseDiffItem[];
}

export interface GateConfig {
  allow_incomplete?: boolean;
  min_pass_at_1?: number | null;
  min_pass_pow_k?: number | null;
  max_safety_violations?: number | null;
  max_avg_cost_usd?: number | null;
  max_p95_duration_ms?: number | null;
  max_pass_rate_drop?: number | null;
  max_regressions?: number | null;
  max_cost_increase_pct?: number | null;
  max_new_safety_violations?: number | null;
  require_significant_drop?: boolean;
}

export interface GateEvaluateRequest {
  candidate_run_id: string;
  baseline_run_id?: string | null;
  pass_mode: PassMode;
  rules: GateConfig;
  bootstrap_samples?: number;
  confidence?: number;
  seed?: number;
}

export interface GateCheckResult {
  rule: string;
  passed: boolean;
  actual: number | null;
  threshold: number;
  message: string;
}

export interface GateResult {
  passed: boolean;
  candidate_run_id: string;
  baseline_run_id: string | null;
  pass_mode: PassMode;
  checks: GateCheckResult[];
  summary: string;
}
