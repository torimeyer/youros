import type { TimePeriod } from '../../components/TimeFilter'

export type UsageTabId = 'overview' | 'plans' | 'history'
export type UsageScope = 'all' | 'youros'

/** Legacy 4-bucket kind preserved for API/badge backwards compatibility. */
export type BillingKind = 'plan' | 'api' | 'estimate' | 'unavailable'

/** Orthogonal per-event billing method (mutually exclusive, sums to 100%). */
export type BillingMethod = 'subscription' | 'metered_api' | 'unknown'
export type PricingStatus = 'priced' | 'unpriced'
export type UsageProviderKey = 'claude' | 'codex' | 'gemini' | 'other'

export interface BillingBuckets {
  plan_tokens: number
  plan_runs: number
  api_spend_usd: number
  api_runs: number
  estimated_api_equivalent_usd: number
  estimated_runs: number
  unavailable_runs: number
}

export interface BillingMethodBreakdown {
  subscription_tokens: number
  subscription_requests: number
  subscription_pct: number
  metered_api_tokens: number
  metered_api_requests: number
  metered_api_pct: number
  unknown_tokens: number
  unknown_requests: number
  unknown_pct: number
}

export interface CostEstimatesSummary {
  estimated_api_charges_usd: number
  priced_metered_requests: number
  unpriced_metered_requests: number
  subscription_api_equivalent_usd: number
  priced_subscription_requests: number
  unpriced_subscription_requests: number
  pricing_version: string
  pricing_verified_date: string
}

export interface IndexingStatus {
  state: 'ready' | 'indexing'
  progress_pct: number
  providers_indexed: Record<string, { state: 'ready' | 'indexing' | 'disabled'; files_done: number; files_total: number }>
}

export interface LocalSourcesSettings {
  claude_history: boolean
  codex_history: boolean
  gemini_history: boolean
}

export interface ProviderBreakdown {
  provider: UsageProviderKey
  label: string
  requests: number
  new_input_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  total_input_tokens: number
  output_tokens: number
  reasoning_tokens: number
  total_tokens: number
  billing_method: BillingMethod
  estimated_api_charges_usd: number
  subscription_api_equivalent_usd: number
}

export interface ModelBreakdown {
  model: string
  provider?: UsageProviderKey
  runtime?: string
  /** Rows of any kind. Use `requests` for model requests. */
  count: number
  requests?: number
  total_budget: number
  input_tokens: number
  output_tokens: number
  cache_creation_input_tokens?: number
  cache_read_input_tokens?: number
  reasoning_tokens?: number
  total_input_tokens?: number
  total_tokens?: number
  billing_kind?: BillingKind
  billing_method?: BillingMethod
  pricing_status?: PricingStatus
}

export interface DateBreakdown {
  date: string
  /** Rows of any kind. Use `requests` for model requests. */
  count: number
  requests?: number
  total_budget: number
  input_tokens: number
  output_tokens: number
  cache_creation_input_tokens?: number
  cache_read_input_tokens?: number
  total_input_tokens?: number
  total_tokens?: number
}

export interface ProjectBreakdown {
  project_id: string
  label: string
  repo_path: string | null
  requests: number
  agent_runs: number
  total_tokens: number
  total_input_tokens: number
  output_tokens: number
  estimated_api_charges_usd: number
}

export interface JourneyBreakdown {
  journey_id: string
  spec_id: string | null
  label: string
  requests: number
  total_tokens: number
  window_start: string
  window_end: string
}

export interface CostEntry {
  id?: string
  name: string
  event: string
  provider?: UsageProviderKey
  runtime?: string
  origin?: 'youros' | 'external'
  model: string
  budget: number
  input_tokens: number
  output_tokens: number
  cache_creation_input_tokens?: number
  cache_read_input_tokens?: number
  reasoning_tokens?: number
  total_tokens?: number
  breakdown_available?: boolean
  timestamp: string
  message_count?: number
  billing_kind?: BillingKind
  billing_method?: BillingMethod
  pricing_status?: PricingStatus
  project_id?: string
  project_label?: string
  session_id?: string | null
  transcript_supported?: boolean
  agent_name?: string | null
}

export interface TypeBreakdown {
  event: string
  count: number
  total_budget: number
  input_tokens: number
  output_tokens: number
}

export interface CostData {
  ledger_revision?: number
  indexed_at?: string
  indexing_status?: IndexingStatus
  pricing_version?: string
  scope?: UsageScope
  period: TimePeriod | string
  total_budget: number
  total_cost_usd?: number
  total_input_tokens: number
  total_input_tokens_with_cache?: number
  total_output_tokens: number
  total_reasoning_tokens?: number
  total_cache_read_tokens?: number
  total_cache_creation_tokens?: number
  total_tokens?: number
  context_reuse_pct?: number
  event_count: number
  model_request_count?: number
  agent_count: number
  by_provider?: ProviderBreakdown[]
  by_model: ModelBreakdown[]
  by_date: DateBreakdown[]
  by_type: TypeBreakdown[]
  by_project?: ProjectBreakdown[]
  by_journey?: JourneyBreakdown[]
  agents: CostEntry[]
  billing_buckets?: BillingBuckets
  billing_breakdown?: BillingMethodBreakdown
  cost_estimates?: CostEstimatesSummary
  local_sources?: LocalSourcesSettings
}

export interface SavingsData {
  available: boolean
  savings_usd?: number
  cache_efficiency_pct?: number
  compression_pct?: number
  cost_without_ostk_usd?: number
  cost_with_ostk_usd?: number
  conversation_cache_pct?: number
  conversation_cache_tokens?: number
  conversation_cache_read_tokens?: number
  conversation_cache_creation_tokens?: number
  subscription_savings_usd?: number
  subscription_input_tokens?: number
  subscription_output_tokens?: number
  squash_tokens_saved?: number
  period?: string
}

export interface KernelCacheData {
  api_calls?: number
  cache_read_tokens?: number
  cache_create_tokens?: number
  cache_create_5m_tokens?: number
  cache_create_1h_tokens?: number
  hit_rate_pct?: number
  invalidation_events?: number
  prefill_split?: {
    cold?: { calls: number; create_tokens: number }
    compaction_re_prefill?: { calls: number; create_tokens: number }
    mid_session_thrash?: { calls: number; create_tokens: number }
  }
}

export interface ExplainPayload {
  metric: string
  formula: string
  numerator: { value: unknown; label: string; source: string }
  denominator: { value: unknown; label: string; source: string } | null
  result: unknown
  result_label: string
  window: string
  note?: string | null
}

export interface QuotaWindowSnapshot {
  window_key: 'five_hour' | 'seven_day'
  label: string
  status: 'ok' | 'cooldown_rejected' | 'expired' | 'unavailable'
  used_percent: number | null
  resets_at_epoch: number | null
  resets_at_iso: string | null
  observed_at_epoch: number | null
  observed_at_iso: string | null
  is_expired: boolean
}

export interface ModelLimitWindow {
  requests: number
  tokens: number
  status: 'ok' | 'cooldown_rejected' | 'expired' | 'unavailable'
  used_percent: number | null
  resets_at_epoch: number | null
  resets_at_iso: string | null
  observed_at_epoch: number | null
  observed_at_iso: string | null
  is_expired: boolean
  scope: 'provider_shared' | 'activity_only'
}

export interface ModelLimitSnapshot {
  model_id: string
  display_name: string
  provider: 'claude' | 'gemini' | 'codex'
  last_used_epoch: number | null
  five_hour: ModelLimitWindow
  seven_day: ModelLimitWindow
}

export interface ProviderModelLimits {
  quota_windows: QuotaWindowSnapshot[]
  model_limits: ModelLimitSnapshot[]
}

export interface ModelLimitsResponse {
  ledger_revision: number
  claude: ProviderModelLimits
  gemini: ProviderModelLimits
  codex: ProviderModelLimits
}

export interface ProviderDailyEntry {
  date: string
  messages: number
  requests?: number
  input_tokens: number
  output_tokens: number
  total_tokens?: number
}

export interface ProviderUsageStatus {
  auth_source: string
  connection_state?: 'ready' | 'needs_sign_in' | 'plan_off' | 'not_installed' | 'too_old' | 'unknown'
  plan_tier?: string | null
  account_label?: string | null
  billing_kind?: BillingKind
  billing_method?: BillingMethod
  messages_today: number
  requests_today?: number
  tokens_today: number
  total_messages: number
  total_requests?: number
  recent_daily: ProviderDailyEntry[]
  session_tokens?: Record<string, number>
  quota_available: boolean
  quota_note: string
  quota_windows?: QuotaWindowSnapshot[]
  model_limits?: ModelLimitSnapshot[]
  manage_url?: string | null
}

export interface UsageProvidersResponse {
  ledger_revision?: number
  indexed_at?: string
  allow_paid_fallback?: boolean
  codex_enabled?: boolean
  claude: ProviderUsageStatus
  gemini: ProviderUsageStatus
  codex?: ProviderUsageStatus
}
