import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AlertCircle,
  CheckCircle2,
  CornerDownLeft,
  KeyRound,
  LogOut,
  Mic,
  Pause,
  Play,
  Plus,
  ShieldAlert,
  Square,
  XCircle,
} from 'lucide-react'
import {
  WorkspaceApiError,
  checkAgentSession,
  controlAgentRun,
  createAgentRun,
  createAgentTask,
  decideAgentApproval,
  ensureAgentSession,
  fetchAgentRun,
  fetchAgentRuns,
  fetchAgentStatus,
  fetchAgentTasks,
  logoutAgentSession,
  newRequestId,
  reconcileAgentIntent,
} from '../api'
import type { AgentSessionInfo, AgentTaskItem } from '../api'
import type {
  AgentRun,
  AgentRunBundle,
  AgentStatusResponse,
  InputSource,
  SpeechLang,
} from '../types'
import { useVoiceInput } from '../useVoiceInput'
import { Waveform } from './Waveform'

function formatTime(unixSeconds: number): string {
  return new Date(unixSeconds * 1000).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

const STATUS_BADGE: Record<string, string> = {
  VERIFIED: 'ok',
  AWAITING_APPROVAL: 'amber',
  RECONCILING: 'amber',
  RETRY_SCHEDULED: 'amber',
  CANCELLATION_REQUESTED: 'amber',
  PAUSED: 'amber',
  INTERRUPTED: 'amber',
  FAILED: 'bad',
  TIMED_OUT: 'bad',
  CANCELLED: '',
}

export function AgentView({
  defaultLang,
  onSessionChange,
}: {
  defaultLang: SpeechLang
  onSessionChange?: (session: AgentSessionInfo | null) => void
}) {
  const [status, setStatus] = useState<AgentStatusResponse | null>(null)
  const [session, setSession] = useState<AgentSessionInfo | null>(null)
  const [authChecked, setAuthChecked] = useState(false)
  const [tokenInput, setTokenInput] = useState('')
  const [runs, setRuns] = useState<AgentRun[]>([])
  const [agentTasks, setAgentTasks] = useState<AgentTaskItem[]>([])
  const [newTaskTitle, setNewTaskTitle] = useState('')
  const [active, setActive] = useState<AgentRunBundle | null>(null)
  const [prompt, setPrompt] = useState('')
  const [source, setSource] = useState<InputSource>('text')
  const [lang, setLang] = useState<SpeechLang>(defaultLang)
  const [budgetCap, setBudgetCap] = useState(0.05)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [sseState, setSseState] = useState<'idle' | 'live' | 'reconnecting' | 'disconnected'>('idle')
  const [sseNonce, setSseNonce] = useState(0)

  const rejectRef = useRef<HTMLButtonElement>(null)
  const focusedApprovalRef = useRef<string | null>(null)
  const retryRef = useRef<{ key: string; prompt: string; source: InputSource } | null>(null)
  const cursorRef = useRef(0)
  const sessionGenRef = useRef(0)
  const onSessionChangeRef = useRef(onSessionChange)
  onSessionChangeRef.current = onSessionChange
  const isDurablePg = status?.backend === 'postgres-durable'

  const voice = useVoiceInput(transcript => {
    setPrompt(transcript)
    setSource('voice')
    retryRef.current = null
    setNotice('Transcript ready. Edit if needed, then press Run.')
  })

  const clearSessionState = useCallback((message: string) => {
    sessionGenRef.current += 1
    voice.cancel()
    retryRef.current = null
    setSession(null)
    onSessionChangeRef.current?.(null)
    setActive(null)
    setRuns([])
    setAgentTasks([])
    setTokenInput('')
    setNewTaskTitle('')
    setPrompt('')
    setSource('text')
    setAuthChecked(true)
    setNotice(message)
  }, [voice.cancel])

  const loadRuns = useCallback(async (gen: number = sessionGenRef.current) => {
    const data = await fetchAgentRuns()
    if (gen !== sessionGenRef.current) return []
    setRuns(data.runs)
    return data.runs
  }, [])

  const loadTasks = useCallback(async (gen: number = sessionGenRef.current) => {
    const data = await fetchAgentTasks()
    if (gen !== sessionGenRef.current) return []
    setAgentTasks(data.tasks)
    return data.tasks
  }, [])

  const hydrateAuthenticated = useCallback(async (
    mountedCheck: () => boolean = () => true,
    gen: number = sessionGenRef.current,
  ) => {
    const [st, list, taskList] = await Promise.all([
      fetchAgentStatus(),
      fetchAgentRuns(),
      fetchAgentTasks().catch(() => ({ tasks: [] as AgentTaskItem[] })),
    ])
    if (!mountedCheck() || gen !== sessionGenRef.current) return
    setStatus(st)
    setRuns(list.runs)
    setAgentTasks(taskList.tasks)
    if (list.runs.length > 0) {
      const bundle = await fetchAgentRun(list.runs[0].id)
      if (mountedCheck() && gen === sessionGenRef.current) {
        setActive(prev => prev ?? bundle)
      }
    }
  }, [])

  useEffect(() => {
    let mounted = true
    const gen = sessionGenRef.current
    ;(async () => {
      try {
        const st = await fetchAgentStatus()
        if (!mounted || gen !== sessionGenRef.current) return
        setStatus(st)
        let current = await checkAgentSession()
        if (!mounted || gen !== sessionGenRef.current) return
        if (!current && st.backend !== 'postgres-durable') {
          current = await ensureAgentSession()
        }
        if (!mounted || gen !== sessionGenRef.current) return
        setSession(current)
        onSessionChangeRef.current?.(current)
        if (current) {
          await hydrateAuthenticated(() => mounted, gen)
        }
      } catch (err) {
        if (mounted && gen === sessionGenRef.current) {
          setError(err instanceof Error ? err.message : 'Agent runtime unavailable.')
        }
      } finally {
        if (mounted && gen === sessionGenRef.current) setAuthChecked(true)
      }
    })()
    return () => {
      mounted = false
    }
  }, [hydrateAuthenticated])

  async function handleSignIn() {
    const raw = tokenInput.trim()
    if (!raw || busy) return
    setBusy(true)
    setError('')
    setNotice('')
    const gen = ++sessionGenRef.current
    try {
      const info = await ensureAgentSession(raw)
      if (gen !== sessionGenRef.current) return
      setTokenInput('')
      setActive(null)
      setRuns([])
      setAgentTasks([])
      setNewTaskTitle('')
      setPrompt('')
      setSource('text')
      setSession(info)
      onSessionChangeRef.current?.(info)
      setNotice(`Signed in as ${info.username}.`)
      await hydrateAuthenticated(() => true, gen)
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Sign-in failed.')
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleLogout() {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await logoutAgentSession()
      clearSessionState('Signed out and session revoked.')
    } catch (err) {
      if (err instanceof WorkspaceApiError && err.info.status === 401) {
        clearSessionState('Session was already expired or revoked.')
      } else {
        setError(
          err instanceof Error
            ? `Could not confirm sign-out: ${err.message} Retry Sign out to revoke your session.`
            : 'Could not confirm sign-out with the server. Retry Sign out to revoke your session.',
        )
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleCreateTask() {
    const title = newTaskTitle.trim()
    if (!title || busy) return
    const gen = sessionGenRef.current
    setBusy(true)
    setError('')
    try {
      const { task } = await createAgentTask(title)
      if (gen !== sessionGenRef.current) return
      setNewTaskTitle('')
      setAgentTasks(prev => (
        prev.some(t => t.id === task.id)
          ? prev.map(t => (t.id === task.id ? task : t))
          : [...prev, task]
      ))
      setNotice(`Created task #${task.id} · ${task.title}.`)
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Could not create task.')
      }
    } finally {
      setBusy(false)
    }
  }

  // Subscribe to real SSE event cursor with clean rollover and bounded error backoff.
  useEffect(() => {
    if (!active || !session) {
      setSseState('idle')
      return
    }
    const runId = active.run.id
    if (['VERIFIED', 'FAILED', 'CANCELLED', 'TIMED_OUT'].includes(active.run.status)) {
      setSseState('idle')
      return
    }
    cursorRef.current = active.events.at(-1)?.event_id ?? 0
    const gen = sessionGenRef.current
    let disposed = false
    let streamEnded = false
    let attempts = 0
    let timer: ReturnType<typeof setTimeout> | null = null
    let currentSource: EventSource | null = null

    const refreshActiveRun = () => {
      void fetchAgentRun(runId).then(bundle => {
        if (disposed || gen !== sessionGenRef.current) return
        setActive(bundle)
        if (bundle.run.status === 'VERIFIED') {
          setNotice(prev => (prev.includes('queued') ? '' : prev))
        }
      }).catch(() => {})
      void loadRuns(gen).catch(() => {})
      void loadTasks(gen).catch(() => {})
    }

    const connect = () => {
      if (disposed || streamEnded || gen !== sessionGenRef.current) return
      const es = new EventSource(`/api/agent/runs/${runId}/events?cursor=${cursorRef.current}`)
      currentSource = es
      setSseState(attempts === 0 ? 'live' : 'reconnecting')
      es.addEventListener('agent', evt => {
        if (disposed || streamEnded || gen !== sessionGenRef.current) return
        attempts = 0
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as { event_id?: number }
          if (typeof parsed.event_id === 'number') {
            cursorRef.current = Math.max(cursorRef.current, parsed.event_id)
          }
        } catch {
          // ignore malformed event metadata
        }
        setSseState('live')
        refreshActiveRun()
      })
      es.addEventListener('rollover', evt => {
        if (disposed || streamEnded || gen !== sessionGenRef.current) return
        attempts = 0
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as { cursor?: number }
          if (typeof parsed.cursor === 'number') {
            cursorRef.current = Math.max(cursorRef.current, parsed.cursor)
          }
        } catch {
          // ignore malformed rollover metadata
        }
        es.close()
        if (!disposed && !streamEnded && gen === sessionGenRef.current) {
          timer = setTimeout(connect, 100)
        }
      })
      es.addEventListener('end', evt => {
        if (disposed || gen !== sessionGenRef.current) return
        streamEnded = true
        es.close()
        setSseState('idle')
        try {
          const parsed = JSON.parse((evt as MessageEvent).data) as { status?: string }
          if (parsed.status === 'UNAUTHENTICATED') {
            clearSessionState('Session expired or was revoked. Please sign in again.')
            return
          }
        } catch {
          // ignore malformed end payload
        }
        refreshActiveRun()
      })
      es.onerror = () => {
        es.close()
        if (disposed || streamEnded || gen !== sessionGenRef.current) return
        attempts += 1
        if (attempts > 3) {
          setSseState('disconnected')
          return
        }
        setSseState('reconnecting')
        const delay = 1000 * (2 ** (attempts - 1))
        timer = setTimeout(connect, delay)
      }
    }

    connect()
    return () => {
      disposed = true
      streamEnded = true
      if (timer) clearTimeout(timer)
      currentSource?.close()
    }
  }, [active?.run.id, active?.run.status, session, loadRuns, loadTasks, clearSessionState, sseNonce])

  // Safe default focus on Reject whenever a pending approval appears.
  const pendingApproval = active?.approvals.find(a => a.decision === 'PENDING') ?? null
  useEffect(() => {
    if (!pendingApproval) {
      focusedApprovalRef.current = null
      return
    }
    if (!busy && focusedApprovalRef.current !== pendingApproval.token) {
      rejectRef.current?.focus()
      focusedApprovalRef.current = pendingApproval.token
    }
  }, [pendingApproval, busy])

  async function submitPrompt(reuseKey?: string) {
    const trimmed = prompt.trim()
    if (!trimmed || busy) return
    const existing = retryRef.current
    const idempotencyKey =
      reuseKey ??
      (existing && existing.prompt === trimmed && existing.source === source
        ? existing.key
        : newRequestId())
    retryRef.current = { key: idempotencyKey, prompt: trimmed, source }

    setBusy(true)
    setError('')
    setNotice('')
    const gen = sessionGenRef.current
    try {
      const bundle = await createAgentRun({
        prompt: trimmed,
        input_source: source,
        speech_provenance: source === 'voice' ? 'real-mic' : 'text',
        router_mode: 'rules',
        budget_cap_usd: budgetCap,
        max_steps: 5,
        idempotency_key: idempotencyKey,
      })
      if (gen !== sessionGenRef.current) return
      retryRef.current = null
      setActive(bundle)
      setPrompt('')
      setSource('text')
      await Promise.all([loadRuns(gen), loadTasks(gen).catch(() => [])])
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Agent run failed.')
      }
    } finally {
      setBusy(false)
    }
  }

  async function selectRun(runId: string) {
    const gen = sessionGenRef.current
    setBusy(true)
    setError('')
    try {
      const bundle = await fetchAgentRun(runId)
      if (gen !== sessionGenRef.current) return
      setActive(bundle)
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Could not load run.')
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleApproval(decision: 'APPROVED' | 'REJECTED') {
    if (!active || !pendingApproval || busy) return
    const gen = sessionGenRef.current
    setBusy(true)
    setError('')
    try {
      const bundle = await decideAgentApproval(active.run.id, pendingApproval.token, decision)
      if (gen !== sessionGenRef.current) return
      setActive(bundle)
      if (decision === 'REJECTED') {
        setNotice('Rejected. No state changed.')
      } else if (bundle.run.status === 'VERIFIED') {
        setNotice('Approved and verified.')
      } else if (bundle.run.status === 'QUEUED') {
        setNotice('Approved and queued for background execution.')
      } else if (bundle.run.status === 'RECONCILING') {
        setNotice('Approved; awaiting external outcome reconciliation.')
      } else {
        setNotice(`Approval recorded; current status: ${bundle.run.status}.`)
      }
      await Promise.all([loadRuns(gen), loadTasks(gen).catch(() => [])])
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Approval failed.')
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleControl(action: 'pause' | 'resume' | 'cancel') {
    if (!active || busy) return
    const gen = sessionGenRef.current
    setBusy(true)
    setError('')
    try {
      const bundle = await controlAgentRun(active.run.id, action)
      if (gen !== sessionGenRef.current) return
      setActive(bundle)
      await loadRuns(gen)
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : `Could not ${action} run.`)
      }
    } finally {
      setBusy(false)
    }
  }

  async function handleReconcile(intentId: string, confirmed: boolean) {
    if (!active || busy) return
    const gen = sessionGenRef.current
    setBusy(true)
    setError('')
    try {
      const bundle = await reconcileAgentIntent(active.run.id, intentId, confirmed)
      if (gen !== sessionGenRef.current) return
      setActive(bundle)
      await loadRuns(gen)
    } catch (err) {
      if (gen === sessionGenRef.current) {
        setError(err instanceof Error ? err.message : 'Reconciliation failed.')
      }
    } finally {
      setBusy(false)
    }
  }

  const budgetPct = active && active.run.budget_cap_usd > 0
    ? Math.min(100, ((active.run.settled_usd + active.run.reserved_usd) / active.run.budget_cap_usd) * 100)
    : 0

  if (authChecked && !session && isDurablePg) {
    return (
      <div className="bv-settings-grid">
        <div className="bv-agent-status-bar">
          <span className="bv-mode-pill">
            <span className="bv-mode-dot" aria-hidden="true" />
            <span>{status ? `${status.backend} · ${status.tools.length} allowlisted tools` : 'Connecting…'}</span>
          </span>
          <span className="bv-small">
            Cloud stack: {status?.cloud_stack ?? 'checking'} · Mode: {status?.execution_mode ?? 'inline'} · Schema: {status?.postgres_migration ?? '0008'}
          </span>
        </div>

        <form
          id="bv-owner-signin-card"
          className="bv-card bv-card-pad"
          style={{ maxWidth: 520 }}
          onSubmit={e => {
            e.preventDefault()
            void handleSignIn()
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <KeyRound size={18} aria-hidden="true" />
            <h2 className="bv-h2" style={{ margin: 0 }}>Owner sign in required</h2>
          </div>
          <p className="bv-small" style={{ marginTop: 0 }}>
            Anonymous session creation is disabled in PostgreSQL mode. Paste a session token provisioned by{' '}
            <code className="mono">python -m backend.cloud.owner_cli issue-session --username &lt;name&gt;</code>.
            Tokens are exchanged for an HttpOnly cookie and are never stored in localStorage or URLs.
          </p>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginTop: 12 }}>
            <input
              id="bv-owner-token-input"
              type="password"
              autoComplete="off"
              className="bv-input"
              style={{ flex: '1 1 260px', minWidth: 200 }}
              placeholder="Paste owner session token"
              value={tokenInput}
              disabled={busy}
              onChange={e => setTokenInput(e.target.value)}
            />
            <button
              id="bv-owner-signin-btn"
              type="submit"
              className="bv-btn bv-btn-primary"
              disabled={busy || !tokenInput.trim()}
            >
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
          </div>
          {error && (
            <div className="bv-banner error" role="alert" style={{ marginTop: 12 }}>
              <div className="bv-banner-body">
                <AlertCircle size={16} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
                <span>{error}</span>
              </div>
            </div>
          )}
          {notice && (
            <div className="bv-banner ok" role="status" style={{ marginTop: 12 }}>
              <span>{notice}</span>
            </div>
          )}
        </form>
      </div>
    )
  }

  return (
    <div className="bv-agent-layout">
      <div className="bv-card bv-agent-runs" aria-label="Agent conversation history">
        <div className="bv-agent-runs-head">
          <strong style={{ fontSize: 13.5 }}>Runs</strong>
          <button
            type="button"
            className="bv-btn bv-btn-compact bv-btn-ghost"
            onClick={() => {
              setActive(null)
              setPrompt('')
              setSource('text')
              setError('')
              setNotice('')
            }}
          >
            <Plus size={14} aria-hidden="true" />
            <span>New</span>
          </button>
        </div>

        {runs.length === 0 ? (
          <p className="bv-small" style={{ padding: '12px 14px', margin: 0 }}>
            No runs yet. Try a multi-step command.
          </p>
        ) : (
          <div className="bv-agent-run-list">
            {runs.map(item => (
              <button
                key={item.id}
                type="button"
                className={`bv-agent-run-item ${active?.run.id === item.id ? 'selected' : ''}`}
                onClick={() => void selectRun(item.id)}
              >
                <span className="bv-agent-run-prompt">{item.prompt}</span>
                <span className="bv-small tabular">
                  {item.status} · {item.steps_completed} steps
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="bv-agent-main">
        <div className="bv-agent-status-bar">
          <span className="bv-mode-pill">
            <span className="bv-mode-dot" aria-hidden="true" />
            <span>{status ? `${status.backend} · ${status.tools.length} allowlisted tools` : 'Connecting…'}</span>
          </span>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <span className="bv-small">
              Cloud stack: {status?.cloud_stack ?? 'checking'} · Mode: {status?.execution_mode ?? 'inline'} · Schema: {status?.postgres_migration ?? '0008'}
              {status?.dependencies?.workers
                ? ` · Workers: ${status.dependencies.workers.celery_online} celery / ${status.dependencies.workers.dispatcher_online} disp`
                : ''}
              {status?.dependencies?.outbox
                ? ` · Outbox: ${status.dependencies.outbox.pending} pending`
                : ''}
              {status?.cloud_reasons?.length ? ` (${status.cloud_reasons.slice(0, 2).join(', ')})` : ''}
            </span>
            {session && (
              <span className="bv-small" style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                <strong id="bv-owner-username">@{session.username}</strong>
                {isDurablePg && (
                  <button
                    id="bv-owner-logout-btn"
                    type="button"
                    className="bv-btn bv-btn-compact bv-btn-ghost"
                    disabled={busy}
                    onClick={() => void handleLogout()}
                  >
                    <LogOut size={14} aria-hidden="true" />
                    <span>Sign out</span>
                  </button>
                )}
              </span>
            )}
          </div>
        </div>

        {session && isDurablePg && (
          <section className="bv-card bv-card-pad" aria-label="Owner tasks" style={{ marginBottom: 14 }}>
            <div className="bv-section-head" style={{ marginBottom: 8 }}>
              <h2 className="bv-h2" style={{ fontSize: 15, margin: 0 }}>
                Owner tasks ({agentTasks.filter(t => t.status === 'open').length} open)
              </h2>
            </div>
            <form
              style={{ display: 'flex', gap: 8, flexWrap: 'wrap', marginBottom: agentTasks.length ? 10 : 0 }}
              onSubmit={e => {
                e.preventDefault()
                void handleCreateTask()
              }}
            >
              <input
                id="bv-agent-task-input"
                type="text"
                className="bv-input"
                style={{ flex: '1 1 220px', minHeight: 36 }}
                maxLength={160}
                placeholder="New task title"
                value={newTaskTitle}
                disabled={busy}
                onChange={e => setNewTaskTitle(e.target.value)}
              />
              <button
                id="bv-agent-task-add-btn"
                type="submit"
                className="bv-btn bv-btn-compact"
                disabled={busy || !newTaskTitle.trim()}
              >
                <Plus size={14} aria-hidden="true" />
                <span>Add task</span>
              </button>
            </form>
            {agentTasks.length > 0 && (
              <div className="bv-choice-list" id="bv-agent-task-list">
                {agentTasks.map(t => (
                  <div key={t.id} className="bv-diff-row" style={{ borderTop: '1px solid var(--border)', paddingTop: 6 }}>
                    <span className="bv-small">
                      <strong className="mono">#{t.id}</strong> · {t.title}
                    </span>
                    <span className={`bv-status-text ${t.status === 'completed' ? 'ok' : ''}`}>
                      {t.status}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        <form
          className="bv-composer"
          onSubmit={e => {
            e.preventDefault()
            void submitPrompt()
          }}
        >
          <div className="bv-composer-top">
            <span className="bv-state-label">
              <span className="dot" aria-hidden="true" />
              <span>Multi-step agent · offline deterministic planner</span>
            </span>
            <label className="bv-small tabular" style={{ display: 'inline-flex', alignItems: 'center', gap: 6, whiteSpace: 'nowrap' }}>
              <span>Cap $</span>
              <input
                type="number"
                className="bv-input tabular"
                style={{ width: 76, minHeight: 32, padding: '0 8px', fontSize: 12.5, flex: 'none' }}
                min={0}
                max={5}
                step={0.01}
                value={budgetCap}
                onChange={e => setBudgetCap(Math.max(0, Math.min(5, Number(e.target.value) || 0)))}
              />
            </label>
          </div>

          <Waveform
            active={voice.listening || voice.transcribing}
            hasLiveLevels={voice.hasLiveLevels}
            levels={voice.levels}
            label={voice.transcribing ? 'Finalizing transcript' : 'Listening'}
          />

          <textarea
            id="bv-agent-input"
            className="bv-textarea"
            rows={2}
            maxLength={2000}
            value={prompt}
            disabled={busy || voice.listening}
            onChange={e => {
              setPrompt(e.target.value)
              if (!e.target.value) setSource('text')
            }}
            onKeyDown={e => {
              if (e.nativeEvent.isComposing) return
              if (e.key === 'Escape') {
                e.preventDefault()
                voice.cancel()
                setPrompt('')
                setSource('text')
              } else if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                void submitPrompt()
              }
            }}
            placeholder="Add task Read notes and list tasks  ·  List tasks and complete task 1"
          />

          <div className="bv-composer-bar">
            <div className="bv-composer-controls">
              <select
                className="bv-select"
                aria-label="Agent speech language"
                value={lang}
                onChange={e => setLang(e.target.value as SpeechLang)}
                disabled={busy || voice.listening}
              >
                <option value="en-IN">EN · India</option>
                <option value="hi-IN">हिन्दी</option>
              </select>
              <button
                type="button"
                id="bv-agent-mic-btn"
                className={`bv-btn ${voice.listening ? 'bv-btn-amber' : ''}`}
                disabled={busy || (!voice.supported && !voice.listening)}
                onClick={() => (voice.listening ? voice.stop() : voice.start(lang))}
              >
                {voice.listening ? <Square size={15} aria-hidden="true" /> : <Mic size={16} aria-hidden="true" />}
                <span>{voice.listening ? 'Stop' : 'Speak'}</span>
              </button>
            </div>
            <button
              type="submit"
              id="bv-agent-run-btn"
              className="bv-btn bv-btn-primary bv-composer-run"
              disabled={busy || !prompt.trim() || voice.listening}
            >
              <span>{busy ? 'Running…' : 'Run plan'}</span>
              {!busy && <CornerDownLeft size={15} aria-hidden="true" />}
            </button>
          </div>

          {!active && !prompt.trim() && (
            <div className="bv-chips" style={{ marginTop: 12 }}>
              <button type="button" className="bv-chip" onClick={() => setPrompt('Add task Read notes and list tasks')}>
                Add task Read notes and list tasks
              </button>
              <button type="button" className="bv-chip" onClick={() => setPrompt('List tasks and complete task 1')}>
                List tasks and complete task 1
              </button>
            </div>
          )}
        </form>

        {error && (
          <div className="bv-banner error" role="alert">
            <div className="bv-banner-body">
              <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
              <span>{error}</span>
            </div>
          </div>
        )}
        {notice && (
          <div className="bv-banner ok" role="status">
            <div className="bv-banner-body">
              <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
              <span>{notice}</span>
            </div>
          </div>
        )}

        {active && (
          <div className="bv-settings-grid" style={{ marginTop: 18 }}>
            <section className="bv-card bv-card-pad" aria-label="Active run summary">
              <div className="bv-section-head" style={{ flexWrap: 'wrap' }}>
                <div>
                  <span className={`bv-status-text ${STATUS_BADGE[active.run.status] ?? ''}`} id="bv-agent-run-status">
                    {active.run.status}
                  </span>
                  <h2 className="bv-h2" style={{ marginTop: 2 }}>{active.run.prompt}</h2>
                  <p className="bv-small tabular" style={{ margin: '2px 0 0' }}>
                    Run {active.run.id.slice(0, 8)} · {active.run.workflow_version} · {active.run.router_mode} · {active.run.input_source}
                  </p>
                </div>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {['RUNNING', 'AWAITING_APPROVAL', 'PLANNING'].includes(active.run.status) && (
                    <button type="button" className="bv-btn bv-btn-compact" disabled={busy} onClick={() => void handleControl('pause')}>
                      <Pause size={14} aria-hidden="true" />
                      <span>Pause</span>
                    </button>
                  )}
                  {['PAUSED', 'INTERRUPTED'].includes(active.run.status) && (
                    <button type="button" className="bv-btn bv-btn-compact bv-btn-primary" disabled={busy} onClick={() => void handleControl('resume')}>
                      <Play size={14} aria-hidden="true" />
                      <span>{active.run.status === 'INTERRUPTED' ? 'Recover' : 'Resume'}</span>
                    </button>
                  )}
                  {!['VERIFIED', 'CANCELLED', 'FAILED', 'TIMED_OUT'].includes(active.run.status) && (
                    <button type="button" className="bv-btn bv-btn-compact" disabled={busy} onClick={() => void handleControl('cancel')}>
                      <XCircle size={14} aria-hidden="true" />
                      <span>Cancel</span>
                    </button>
                  )}
                </div>
              </div>

              {active.run.error && (
                <div className="bv-banner error" role="alert" style={{ marginTop: 10 }}>
                  <span>{active.run.error}</span>
                </div>
              )}
              {active.run.summary && active.run.status === 'VERIFIED' && (
                <div className="bv-banner ok" role="status" style={{ marginTop: 10 }}>
                  <span>{active.run.summary} · {active.receipts.length} verified {active.receipts.length === 1 ? 'receipt' : 'receipts'}</span>
                </div>
              )}

              <div className="bv-budget-bar-wrap" style={{ marginTop: 14 }}>
                <div className="bv-diff-row">
                  <span className="bv-small">Model budget (separate from infra)</span>
                  <span className="bv-small tabular">
                    Settled ${active.run.settled_usd.toFixed(6)} · Reserved ${active.run.reserved_usd.toFixed(6)} / Cap ${active.run.budget_cap_usd.toFixed(2)}
                  </span>
                </div>
                <div className="bv-progress-track" aria-hidden="true">
                  <div className="bv-progress-fill" style={{ width: `${budgetPct}%` }} />
                </div>
                <div className="bv-diff-row" style={{ marginTop: 4 }}>
                  <span className="bv-small tabular">Tokens: {active.run.input_tokens} in / {active.run.output_tokens} out</span>
                  <span className="bv-small tabular">Infra cost: ${active.run.infra_cost_usd.toFixed(6)} (local)</span>
                </div>
              </div>
            </section>

            {pendingApproval && (
              <section className="bv-attention-card" role="dialog" aria-label="Agent step approval" id="bv-agent-approval">
                <div style={{ minWidth: 0 }}>
                  <span className="bv-attention-meta tabular">
                    <ShieldAlert size={14} style={{ verticalAlign: '-2px', marginRight: 4 }} aria-hidden="true" />
                    Approval required · binding {pendingApproval.binding_hash.slice(0, 12)} · expires {formatTime(pendingApproval.expires_at)}
                  </span>
                  <p className="bv-attention-title">{pendingApproval.target_label}</p>
                  <p className="bv-small mono" style={{ margin: 0 }}>
                    Before: {JSON.stringify(pendingApproval.before)} → After: {JSON.stringify(pendingApproval.after)}
                  </p>
                </div>
                <div className="bv-attention-actions">
                  <button
                    ref={rejectRef}
                    type="button"
                    id="bv-agent-reject-btn"
                    className="bv-btn"
                    disabled={busy}
                    onClick={() => void handleApproval('REJECTED')}
                  >
                    Reject
                  </button>
                  <button
                    type="button"
                    id="bv-agent-approve-btn"
                    className="bv-btn bv-btn-primary"
                    disabled={busy}
                    onClick={() => void handleApproval('APPROVED')}
                  >
                    Approve step
                  </button>
                </div>
              </section>
            )}

            {active.provider_intents.filter(p => p.status === 'UNKNOWN_OUTCOME').map(intent => (
              <section key={intent.id} className="bv-attention-card">
                <div>
                  <span className="bv-attention-meta">Reconciliation required · key {intent.provider_idempotency_key}</span>
                  <p className="bv-attention-title">Provider outcome unknown for {intent.destination}</p>
                  <p className="bv-small" style={{ margin: 0 }}>{intent.detail}</p>
                </div>
                <div className="bv-attention-actions">
                  <button type="button" className="bv-btn" disabled={busy} onClick={() => void handleReconcile(intent.id, false)}>
                    Mark absent
                  </button>
                  <button type="button" className="bv-btn bv-btn-primary" disabled={busy} onClick={() => void handleReconcile(intent.id, true)}>
                    Mark delivered
                  </button>
                </div>
              </section>
            ))}

            <section className="bv-card bv-card-pad" aria-label="Structured execution plan">
              <h3 className="bv-h2" style={{ marginBottom: 12 }}>Execution plan & tool activity</h3>
              <div className="bv-choice-list">
                {active.steps.map(step => (
                  <div key={step.id} className="bv-step-card">
                    <div className="bv-diff-row">
                      <div>
                        <strong className="mono" style={{ fontSize: 13.5 }}>
                          #{step.step_index + 1} · {step.tool_name}
                        </strong>
                        <span className="bv-small" style={{ marginLeft: 8 }}>
                          {step.risk_level} · {step.policy}
                          {step.untrusted_source ? ' · untrusted data' : ''}
                        </span>
                      </div>
                      <span className={`bv-status-text ${STATUS_BADGE[step.status] ?? ''}`}>
                        {step.status}
                      </span>
                    </div>
                    <p className="bv-small" style={{ margin: '4px 0 0' }}>{step.policy_reason}</p>
                    {step.error && (
                      <p className="bv-small" style={{ margin: '4px 0 0', color: 'var(--danger)' }}>{step.error}</p>
                    )}
                    {step.evidence.length > 0 && (
                      <div className="bv-small mono" style={{ marginTop: 6 }}>
                        Evidence: {JSON.stringify(step.evidence)}
                      </div>
                    )}
                    {step.result && (
                      <details className="bv-details">
                        <summary>Observable tool result</summary>
                        <pre className="bv-pre">{JSON.stringify(step.result, null, 2)}</pre>
                      </details>
                    )}
                  </div>
                ))}
              </div>
            </section>

            <section className="bv-card bv-card-pad" aria-label="Execution timeline">
              <div className="bv-section-head" style={{ marginBottom: 10 }}>
                <h3 className="bv-h2">Event timeline (cursor-ordered)</h3>
                {(sseState === 'reconnecting' || sseState === 'disconnected') && (
                  <button
                    type="button"
                    className="bv-btn bv-btn-compact"
                    onClick={() => setSseNonce(n => n + 1)}
                  >
                    {sseState === 'reconnecting' ? 'Reconnecting…' : 'Reconnect stream'}
                  </button>
                )}
              </div>
              <div className="bv-choice-list">
                {active.events.map(ev => (
                  <div key={ev.event_id} className="bv-diff-row" style={{ borderTop: '1px solid var(--border)', paddingTop: 8 }}>
                    <span className="mono bv-small">#{ev.event_id} · {ev.event_type}</span>
                    <span className="bv-small tabular">{formatTime(ev.created_at)}</span>
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}
      </div>
    </div>
  )
}
