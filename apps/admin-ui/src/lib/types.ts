// Response shapes of the control plane's `/api/v1` and the refund agent, as the UI uses them.

export type Figures = {
  requests: number;
  client_errors: number;
  server_errors: number;
  error_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  spend_micro_inr: number;
  saved_micro_inr: number;
  prompt_tokens: number;
  completion_tokens: number;
  cache_hit_rate: number;
  fallback_rate: number;
};

export type TeamFigures = Figures & { team_id: string; team_name: string };
export type HourFigures = Figures & { hour: string };

export type Dashboard = {
  since: string;
  until: string;
  total: Figures;
  teams: TeamFigures[];
  hourly: HourFigures[];
};

export type TraceAttempt = {
  deployment: string;
  provider: string;
  outcome: string;
  error_class: string | null;
  status_code: number | null;
  latency_ms: number | null;
};

export type TraceSummary = {
  trace_id: string;
  ts: string;
  team_id: string;
  team_name: string;
  route: string;
  requested_model: string;
  served_provider: string;
  served_model: string;
  stream: boolean;
  status_code: number;
  error_code: string;
  latency_ms: number;
  ttft_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_micro_inr: number;
  cache: string;
  fallback_used: boolean;
  session_id: string;
  prompt_name: string;
  prompt_version: number;
};

export type TracePage = { traces: TraceSummary[]; total: number };
export type SessionCall = TraceSummary & { attempts: TraceAttempt[] };

export type TraceDetail = SessionCall & {
  org_id: string;
  key_id: string;
  strategy: string;
  cached_tokens: number;
  cache_write_tokens: number;
  usage_estimated: boolean;
  saved_micro_inr: number;
  cache_similarity: number | null;
  pii_counts: Record<string, number>;
  blocked_topic: string;
  schema_result: string;
  prompt_label: string;
};

export type SessionView = {
  session_id: string;
  calls: number;
  cost_micro_inr: number;
  tokens: number;
  latency_ms: number;
  first_at: string;
  last_at: string;
  steps: SessionCall[];
};

export type BudgetPolicy = {
  limit_micro_inr: number | null;
  limit_tokens: number | null;
  strict: boolean;
};

export type RoutePolicy = {
  strategy: "cheapest" | "fastest" | "best_quality";
  candidates: string[];
  strict_model: boolean;
  max_attempts: number;
  per_attempt_timeout_ms: number;
  ttft_timeout_ms: number;
  total_deadline_ms: number;
  max_output_tokens: number | null;
  cache: {
    enabled: boolean;
    ttl_s: number;
    allow_high_temperature: boolean;
    semantic: boolean;
    threshold: number;
  };
  guardrails: { pii_mode: "redact" | "block"; schema_repair: boolean };
  shadow: { deployment: string; sample_rate: number } | null;
};

export type ApiKey = {
  id: string;
  team_id: string;
  name: string;
  last4: string;
  rpm_limit: number | null;
  created_at: string;
  expires_at: string;
  revoked_at: string | null;
};

export type Team = {
  id: string;
  name: string;
  slug: string;
  is_active: boolean;
  created_at: string;
  budget: BudgetPolicy | null;
  blocked_topics: string[];
  routes: Record<string, RoutePolicy>;
  keys: ApiKey[];
};

export type TeamPage = { teams: Team[]; total: number };
export type TeamName = { id: string; name: string };

export type ProviderStatus = "ready" | "no_key" | "paused" | "failing" | "disabled" | "unknown";

export type Provider = {
  name: string;
  host: string;
  status: ProviderStatus;
  has_key: boolean | null;
  models: {
    id: string;
    model: string;
    tier: string;
    is_enabled: boolean;
    price_input_usd_per_mtok: string;
    price_output_usd_per_mtok: string;
  }[];
};

export type ProviderCheck = { is_live: boolean; detail: string };

export type IssuedKey = { team_id: string; key_id: string; api_key: string };

export type Deployment = {
  id: string;
  provider: string;
  model: string;
  tier: string;
  quality_score: number;
};

export type PromptMessage = { role: string; content: string };

export type PromptVersion = {
  version: number;
  messages: PromptMessage[];
  variables_schema: Record<string, unknown>;
  temperature: number | null;
  response_format: Record<string, unknown> | null;
  content_hash: string;
  created_at: string;
};

export type PromptSummary = {
  id: string;
  team_id: string;
  name: string;
  description: string;
  latest_version: number | null;
  labels: Record<string, number>;
  created_at: string;
};

export type PromptDetail = PromptSummary & { versions: PromptVersion[] };

export type Dataset = {
  id: string;
  team_id: string;
  name: string;
  items: number;
  created_at: string;
};

export type EvalRun = {
  id: string;
  team_id: string;
  dataset_id: string;
  prompt_id: string;
  prompt_name: string;
  scorer: Record<string, unknown>;
  status: string;
  expected_results: number;
  created_at: string;
  finished_at: string | null;
};

export type Variant = {
  variant_id: string;
  prompt_version: number;
  deployment_id: string;
  results: number;
  passes: number;
  errors: number;
  accuracy: number | null;
  accuracy_low: number;
  accuracy_high: number;
  p50_latency_ms: number | null;
  p95_latency_ms: number | null;
  cost_micro_inr: number;
  cost_per_item_micro_inr: number | null;
  error_rate: number | null;
};

export type EvalReport = EvalRun & { completed_results: number; variants: Variant[] };

export type EvalResult = {
  output: string;
  score: number;
  latency_ms: number;
  cost_micro_inr: number;
  served_model: string;
  error: string | null;
  trace_id: string | null;
};

export type EvalItem = {
  item_id: string;
  variables: Record<string, unknown>;
  expected: unknown;
  tags: string[];
  results: Record<string, EvalResult>;
};

export type ItemPage = { items: EvalItem[]; total: number };

export type AuditEntry = {
  id: string;
  at: string;
  actor: string;
  action: string;
  target_type: string;
  target_id: string;
  details: Record<string, unknown>;
};

export type AuditPage = { entries: AuditEntry[]; total: number };

export type Customer = { id: string; name: string; city: string };

export type AgentStep = {
  tool: string;
  arguments: Record<string, unknown>;
  result: Record<string, unknown>;
};

export type AgentTurn = {
  reply: string;
  steps: AgentStep[];
  trace_ids: string[];
  escalated: boolean;
};

export type ShadowSample = {
  trace_id: string;
  ts: string;
  primary_deployment: string;
  primary_output: string;
  shadow_output: string;
  shadow_error: string;
  primary_latency_ms: number;
  shadow_latency_ms: number;
  primary_cost_micro_inr: number;
  shadow_cost_micro_inr: number;
  exact_match: boolean;
  overlap: number;
};

export type ShadowComparison = {
  team_id: string;
  team_name: string;
  route: string;
  candidate: string;
  primary_deployments: string[];
  pairs: number;
  answered: number;
  error_rate: number;
  primary_p50_latency_ms: number;
  primary_p95_latency_ms: number;
  shadow_p50_latency_ms: number;
  shadow_p95_latency_ms: number;
  delta_p50_latency_ms: number;
  delta_p95_latency_ms: number;
  primary_cost_micro_inr: number;
  shadow_cost_micro_inr: number;
  delta_cost_micro_inr: number;
  agreement_rate: number;
  mean_overlap: number;
  samples: ShadowSample[];
};

export type ShadowReport = { since: string; until: string; comparisons: ShadowComparison[] };
