import type {
  AgentRun,
  AgentRunBundle,
  AgentStatusResponse,
  ApiErrorInfo,
  CommandResponse,
  DecisionResponse,
  EvalCasesResponse,
  EvalResultRow,
  EvalSuiteKey,
  EvalSuiteResponse,
  EvalSummary,
  InputSource,
  Receipt,
  TaskItem,
  WorkspaceState,
} from './types'

export class WorkspaceApiError extends Error {
  info: ApiErrorInfo
  constructor(info: ApiErrorInfo) {
    super(info.message)
    this.info = info
  }
}

export function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `bv-${crypto.randomUUID()}`
  }
  return `bv-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<{ data: T; headers: Headers }> {
  let response: Response
  try {
    response = await fetch(url, init)
  } catch {
    throw new WorkspaceApiError({
      message: 'Could not reach the local BranchVoice server. Check it is running and retry.',
      status: 0,
      network: true,
    })
  }
  let body: Record<string, unknown> = {}
  let parseFailed = false
  try {
    body = (await response.json()) as Record<string, unknown>
  } catch {
    parseFailed = true
    body = {}
  }
  if (!response.ok) {
    const detail = typeof body.detail === 'string'
      ? body.detail
      : 'Check the command and try again.'
    const choices = Array.isArray(body.choices) ? (body.choices as TaskItem[]) : undefined
    throw new WorkspaceApiError({ message: detail, status: response.status, choices })
  }
  if (parseFailed) {
    throw new WorkspaceApiError({
      message: 'Received an unreadable response from the server. Retrying will reuse the same request ID.',
      status: response.status,
      network: true,
    })
  }
  return { data: body as T, headers: response.headers }
}

export async function fetchWorkspaceState(): Promise<WorkspaceState> {
  const { data } = await requestJson<WorkspaceState>('/api/tasks')
  return data
}

export async function sendCommand(
  text: string,
  source: InputSource,
  requestId: string,
): Promise<CommandResponse> {
  const { data, headers } = await requestJson<CommandResponse>('/api/tasks/command', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, source, request_id: requestId }),
  })
  return {
    ...data,
    idempotentReplay: headers.get('X-BranchVoice-Idempotent-Replay') === '1',
  }
}

export async function sendDecision(
  token: string,
  decision: 'confirm' | 'cancel',
): Promise<DecisionResponse> {
  const { data } = await requestJson<DecisionResponse>('/api/tasks/decision', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token, decision }),
  })
  return data
}

export async function searchReceipts(params: {
  q?: string
  action?: 'all' | 'created' | 'listed' | 'completed'
  source?: 'all' | 'text' | 'voice'
  limit?: number
}): Promise<{ receipts: Receipt[]; count: number }> {
  const query = new URLSearchParams()
  if (params.q) query.set('q', params.q)
  if (params.action) query.set('action', params.action)
  if (params.source) query.set('source', params.source)
  if (params.limit) query.set('limit', String(params.limit))
  const { data } = await requestJson<{ receipts: Receipt[]; count: number }>(
    `/api/tasks/receipts?${query.toString()}`,
  )
  return data
}

export async function fetchEvalCases(suite: EvalSuiteKey = 'all'): Promise<EvalCasesResponse> {
  const { data } = await requestJson<EvalCasesResponse>(`/api/eval/cases?suite=${suite}`)
  return data
}

export async function runEvalSuite(payload: {
  suite: EvalSuiteKey
  mode: 'rules' | 'claude'
  allow_live: boolean
  max_calls: number
}): Promise<EvalSuiteResponse> {
  const { data } = await requestJson<EvalSuiteResponse>('/api/eval/run-suite', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return data
}

export async function runEvalCase(payload: {
  case_id: string
  mode: 'rules' | 'claude'
  source: InputSource
  speech_provenance?: 'text' | 'real-mic' | 'simulated-stub'
  transcript?: string
  corrected_transcript?: string
  allow_live: boolean
}): Promise<{
  mode: string
  speech_provenance?: string
  result: EvalResultRow
  corrected_result: EvalResultRow | null
  summary: EvalSummary
}> {
  const { data } = await requestJson<{
    mode: string
    speech_provenance?: string
    result: EvalResultRow
    corrected_result: EvalResultRow | null
    summary: EvalSummary
  }>('/api/eval/run-case', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return data
}

// ---------- Phase 4 Durable Agent API ----------
export interface AgentTaskItem {
  id: number
  title: string
  status: 'open' | 'completed'
  version: number
  created_at: number
}

export interface AgentSessionInfo {
  owner_id: string
  username: string
  backend: string
}

export async function checkAgentSession(): Promise<AgentSessionInfo | null> {
  try {
    const { data } = await requestJson<AgentSessionInfo>('/api/agent/session')
    return data
  } catch (err) {
    if (err instanceof WorkspaceApiError && err.info.status === 401) {
      return null
    }
    throw err
  }
}

export async function ensureAgentSession(bearerToken?: string): Promise<AgentSessionInfo> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (bearerToken && bearerToken.trim()) {
    headers.Authorization = `Bearer ${bearerToken.trim()}`
  }
  const { data } = await requestJson<AgentSessionInfo>(
    '/api/agent/session',
    { method: 'POST', headers, body: '{}' },
  )
  return data
}

export async function logoutAgentSession(): Promise<{ logged_out: boolean; revoked: boolean }> {
  const { data } = await requestJson<{ logged_out: boolean; revoked: boolean }>(
    '/api/agent/logout',
    { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' },
  )
  return data
}

export async function fetchAgentTasks(): Promise<{ tasks: AgentTaskItem[] }> {
  const { data } = await requestJson<{ tasks: AgentTaskItem[] }>('/api/agent/tasks')
  return data
}

export async function createAgentTask(title: string): Promise<{ task: AgentTaskItem }> {
  const { data } = await requestJson<{ task: AgentTaskItem }>('/api/agent/tasks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  })
  return data
}

export async function fetchPendingAgentApprovals(): Promise<{ approvals: Record<string, unknown>[] }> {
  const { data } = await requestJson<{ approvals: Record<string, unknown>[] }>('/api/agent/approvals/pending')
  return data
}

export async function fetchAgentStatus(): Promise<AgentStatusResponse> {
  const { data } = await requestJson<AgentStatusResponse>('/api/agent/status')
  return data
}

export async function fetchAgentRuns(): Promise<{ runs: AgentRun[] }> {
  const { data } = await requestJson<{ runs: AgentRun[] }>('/api/agent/runs')
  return data
}

export async function fetchAgentRun(runId: string): Promise<AgentRunBundle> {
  const { data } = await requestJson<AgentRunBundle>(`/api/agent/runs/${runId}`)
  return data
}

export async function createAgentRun(payload: {
  prompt: string
  input_source: InputSource
  speech_provenance: 'text' | 'real-mic' | 'simulated-stub'
  router_mode: 'rules' | 'claude'
  budget_cap_usd: number
  max_steps: number
  idempotency_key: string
}): Promise<AgentRunBundle> {
  const { data } = await requestJson<AgentRunBundle>('/api/agent/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  return data
}

export async function decideAgentApproval(
  runId: string,
  token: string,
  decision: 'APPROVED' | 'REJECTED',
): Promise<AgentRunBundle> {
  const { data } = await requestJson<AgentRunBundle>(`/api/agent/runs/${runId}/approval`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ token, decision }),
  })
  return data
}

export async function controlAgentRun(
  runId: string,
  action: 'pause' | 'resume' | 'cancel',
): Promise<AgentRunBundle> {
  const { data } = await requestJson<AgentRunBundle>(`/api/agent/runs/${runId}/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}',
  })
  return data
}

export async function reconcileAgentIntent(
  runId: string,
  intentId: string,
  providerConfirmed: boolean,
  providerRef = '',
): Promise<AgentRunBundle> {
  const { data } = await requestJson<AgentRunBundle>(`/api/agent/runs/${runId}/reconcile`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      intent_id: intentId,
      provider_confirmed: providerConfirmed,
      provider_ref: providerRef,
    }),
  })
  return data
}
