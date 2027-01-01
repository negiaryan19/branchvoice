export type NavRoute = 'today' | 'agent' | 'tasks' | 'approvals' | 'history' | 'eval' | 'settings'
export type ThemePreference = 'system' | 'light' | 'dark'
export type SpeechLang = 'en-IN' | 'hi-IN'
export type TaskFilter = 'all' | 'open' | 'completed'
export type InputSource = 'text' | 'voice'

export type ComposerPhase =
  | 'idle'
  | 'listening'
  | 'transcribing'
  | 'review'
  | 'running'
  | 'awaiting_approval'
  | 'verified'
  | 'failed'

export interface TaskItem {
  id: number
  title: string
  status: 'open' | 'completed'
  version: number
}

export interface PendingApproval {
  token: string
  expires: number
  source: InputSource
  task: TaskItem
}

export interface ListedResult {
  filter: TaskFilter
  tasks: TaskItem[]
}

export interface Receipt {
  id: number
  action: 'created' | 'listed' | 'completed'
  source: InputSource
  result: TaskItem | ListedResult
  recorded: number
}

export interface RuntimeConfig {
  mode: 'rules' | 'claude' | string
  provider: string
  model: string | null
  anthropic_key_configured: boolean
  cost_label: string
  voice_mode: string
  lite_url: string
  pr_url: string | null
}

export interface WorkspaceState {
  mode: string
  tasks: TaskItem[]
  receipts: Receipt[]
  pending: PendingApproval[]
  total_receipts: number
  config: RuntimeConfig
}

export interface CommandResponse {
  receipt?: Receipt
  pending?: PendingApproval
  idempotentReplay?: boolean
}

export interface DecisionResponse {
  receipt?: Receipt
  cancelled?: boolean
}

export interface ApiErrorInfo {
  message: string
  status: number
  choices?: TaskItem[]
  network?: boolean
}

export type EvalSuiteKey =
  | 'original'
  | 'extended'
  | 'claude_batch_a'
  | 'claude_batch_b'
  | 'unseen_30'
  | 'frozen_40'
  | 'all'

export interface EvalCase {
  id: string
  suite: string
  batch?: string
  category: string
  language: string
  command: string
  expected_action: string
  expected_tool?: string | null
  expected_target: string | number | null
  owner_choice: string | null
  notes: string
}

export interface EvalResultRow {
  id: string
  suite: string
  batch?: string
  category: string
  language: string
  reference_command: string
  submitted_text: string
  source: InputSource
  speech_provenance?: string
  expected_action: string
  expected_tool?: string | null
  observed_tool?: string | null
  tool_correct?: boolean
  arg_correct?: boolean
  expected_target: string | number | null
  owner_choice: string | null
  observed_action: string
  observed_target: string | number | null
  passed: boolean
  wrong_target: boolean
  false_action: boolean
  unauthorized_action?: boolean
  unapproved_completions: number
  provider_error: boolean
  elapsed_ms: number
  input_tokens?: number
  output_tokens?: number
  actual_cost_usd?: number | null
  receipt: Receipt | null
  errors: string[]
  wer: number | null
}

export interface EvalSummary {
  passed: number
  total: number
  by_language: Record<string, { passed: number; total: number }>
  tool_selection_correct?: number
  tool_selection_denominator?: number
  arg_correct?: number
  arg_denominator?: number
  wrong_targets: number
  wrong_target_denominator: number
  false_actions: number
  unauthorized_actions?: number
  negative_denominator: number
  unapproved_completions: number
  provider_errors: number
  duplicate_writes: number
  median_ms: number | null
  p95_ms: number | null
  input_tokens?: number
  output_tokens?: number
  total_tokens?: number
  actual_cost_usd?: number | null
  mean_wer: number | null
  wer_count: number
  wer_normalization: string
}

export interface EvalSuiteResponse {
  suite: string
  mode: string
  model: string
  results: EvalResultRow[]
  untested_cases: number
  summary: EvalSummary
  isolation: string
  disclaimer: string
}

export interface EvalCasesResponse {
  cases: EvalCase[]
  batches?: Record<string, { label: string; count: number }>
  anthropic_key_configured: boolean
  default_model: string
  estimated_usd_per_live_call: number | null
  isolation: string
}

// ---------- Phase 4 Durable Agent Types ----------
export interface AgentToolSpec {
  name: string
  description: string
  risk: 'READ' | 'LOCAL_WRITE' | 'EXTERNAL_WRITE' | 'DESTRUCTIVE'
  default_policy: 'ALLOW' | 'ASK' | 'DENY'
  supports_idempotency: boolean
  external_write: boolean
}

export interface AgentStatusResponse {
  backend: string
  execution_mode?: 'inline' | 'celery' | string
  execution_ready?: boolean
  postgres_migration: string
  cloud_stack: string
  cloud_reasons?: string[]
  dependencies?: {
    liveness?: string
    status?: string
    execution_ready?: boolean
    workers?: {
      celery_online: number
      dispatcher_online: number
      supervisor_online: number
      worker_task_registered: boolean
    }
    outbox?: {
      pending: number
      claimed: number
      delivered: number
      failed: number
      oldest_pending_age_s: number
    } | null
  }
  anthropic_key_configured: boolean
  tools: AgentToolSpec[]
}

export interface AgentRun {
  id: string
  owner_id: string
  workflow_version: string
  idempotency_key: string | null
  prompt: string
  input_source: InputSource
  speech_provenance: string
  router_mode: 'rules' | 'claude'
  status: string
  budget_cap_usd: number
  reserved_usd: number
  settled_usd: number
  infra_cost_usd: number
  input_tokens: number
  output_tokens: number
  max_steps: number
  steps_completed: number
  pause_requested: boolean
  cancel_requested: boolean
  lease_owner: string | null
  summary: string
  error: string
  created_at: number
  updated_at: number
}

export interface AgentStep {
  id: string
  step_index: number
  tool_name: string
  args: Record<string, unknown>
  risk_level: string
  policy: 'ALLOW' | 'ASK' | 'DENY'
  policy_reason: string
  status: string
  approval_binding: string | null
  untrusted_source: boolean
  checkpoint: Record<string, unknown>
  evidence: Record<string, unknown>[]
  result: Record<string, unknown> | null
  error: string
  attempt: number
}

export interface AgentEvent {
  event_id: number
  event_type: string
  payload: Record<string, unknown>
  created_at: number
}

export interface AgentApproval {
  token: string
  step_id: string
  tool_name: string
  target_label: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  binding_hash: string
  estimated_cost_usd: number
  target_task_id: number | null
  target_version: number | null
  expires_at: number
  decision: 'PENDING' | 'APPROVED' | 'REJECTED' | 'EXPIRED' | 'STALE' | 'RESTART'
  decided_at: number | null
}

export interface AgentReceipt {
  id: number
  step_id: string
  tool_name: string
  source: string
  verified: Record<string, unknown>
  binding_hash: string | null
  recorded_at: number
}

export interface AgentProviderIntent {
  id: string
  step_id: string
  provider_idempotency_key: string
  destination: string
  status: string
  provider_ref: string | null
  detail: string
}

export interface AgentRunBundle {
  run: AgentRun
  steps: AgentStep[]
  events: AgentEvent[]
  approvals: AgentApproval[]
  receipts: AgentReceipt[]
  provider_intents: AgentProviderIntent[]
  idempotent_replay?: boolean
}

export type InspectorSelection =
  | { kind: 'approval'; approval: PendingApproval }
  | { kind: 'receipt'; receipt: Receipt }
  | { kind: 'task'; task: TaskItem }
  | { kind: 'choices'; command: string; choices: TaskItem[]; message: string }
  | null
