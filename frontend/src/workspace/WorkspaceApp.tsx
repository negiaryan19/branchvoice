import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, RefreshCw } from 'lucide-react'
import {
  WorkspaceApiError,
  fetchWorkspaceState,
  newRequestId,
  sendCommand,
  sendDecision,
} from './api'
import { useVoiceInput } from './useVoiceInput'
import { Sidebar } from './components/Sidebar'
import { Composer } from './components/Composer'
import { Inspector } from './components/Inspector'
import { TodayView } from './components/TodayView'
import { TasksView } from './components/TasksView'
import { ApprovalsView } from './components/ApprovalsView'
import { HistoryView } from './components/HistoryView'
import { EvalLabView } from './components/EvalLabView'
import { SettingsView } from './components/SettingsView'
import { AgentView } from './components/AgentView'
import type {
  ComposerPhase,
  InputSource,
  InspectorSelection,
  NavRoute,
  SpeechLang,
  TaskFilter,
  TaskItem,
  ThemePreference,
  WorkspaceState,
} from './types'

function routeFromPath(pathname: string): NavRoute {
  if (pathname.startsWith('/agent')) return 'agent'
  if (pathname.startsWith('/approvals')) return 'approvals'
  if (pathname.startsWith('/history')) return 'history'
  if (pathname.startsWith('/eval')) return 'eval'
  if (pathname.startsWith('/settings')) return 'settings'
  if (pathname.startsWith('/tasks')) {
    const view = new URLSearchParams(window.location.search).get('view')
    return view === 'tasks' ? 'tasks' : 'today'
  }
  return 'today'
}

function pathForRoute(route: NavRoute): string {
  if (route === 'today') return '/today'
  if (route === 'tasks') return '/tasks?view=tasks'
  return `/${route}`
}

function formatTodayDate(): string {
  return new Intl.DateTimeFormat(undefined, {
    weekday: 'long',
    month: 'long',
    day: 'numeric',
  }).format(new Date())
}

function readStoredTheme(): ThemePreference {
  try {
    const val = localStorage.getItem('branchvoice.theme')
    if (val === 'light' || val === 'dark' || val === 'system') return val
  } catch {
    // ignore storage errors
  }
  return 'system'
}

function readStoredLang(): SpeechLang {
  try {
    const val = localStorage.getItem('branchvoice.lang')
    if (val === 'en-IN' || val === 'hi-IN') return val
  } catch {
    // ignore storage errors
  }
  return 'en-IN'
}

export function WorkspaceApp() {
  const [route, setRoute] = useState<NavRoute>(() => routeFromPath(window.location.pathname))
  const [theme, setTheme] = useState<ThemePreference>(readStoredTheme)
  const [lang, setLang] = useState<SpeechLang>(readStoredLang)
  const [state, setState] = useState<WorkspaceState | null>(null)
  const [loadError, setLoadError] = useState('')
  const [filter, setFilter] = useState<TaskFilter>('all')

  const [text, setText] = useState('')
  const [source, setSource] = useState<InputSource>('text')
  const [phase, setPhase] = useState<ComposerPhase>('idle')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'error' | 'amber' | 'info'; message: string; retry?: () => void } | null>(null)
  const [selection, setSelection] = useState<InspectorSelection>(null)

  const textareaRef = useRef<HTMLTextAreaElement>(null)
  // Retains the same request_id across transport retries for identical payload so retries never duplicate tasks.
  const retryRef = useRef<{ requestId: string; text: string; source: InputSource } | null>(null)

  const voice = useVoiceInput(transcript => {
    setText(transcript)
    setSource('voice')
    setPhase('review')
    retryRef.current = null
    setNotice({ kind: 'amber', message: 'Transcript ready. Edit if needed, then press Run.' })
    setTimeout(() => textareaRef.current?.focus(), 20)
  })

  // Apply theme attribute to document root.
  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const apply = () => {
      const effective = theme === 'system' ? (media.matches ? 'dark' : 'light') : theme
      document.documentElement.dataset.theme = effective
    }
    apply()
    try { localStorage.setItem('branchvoice.theme', theme) } catch { /* ignore */ }
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [theme])

  useEffect(() => {
    try { localStorage.setItem('branchvoice.lang', lang) } catch { /* ignore */ }
  }, [lang])

  useEffect(() => {
    const titles: Record<NavRoute, string> = {
      today: 'Today',
      agent: 'Agent',
      tasks: 'Tasks',
      approvals: 'Approvals',
      history: 'History',
      eval: 'Eval lab',
      settings: 'Settings',
    }
    document.title = `BranchVoice · ${titles[route]}`
  }, [route])

  useEffect(() => {
    const onPop = () => setRoute(routeFromPath(window.location.pathname))
    window.addEventListener('popstate', onPop)
    return () => window.removeEventListener('popstate', onPop)
  }, [])

  const navigate = useCallback((next: NavRoute) => {
    const target = pathForRoute(next)
    if (window.location.pathname + window.location.search !== target) {
      window.history.pushState({}, '', target)
    }
    setRoute(next)
  }, [])

  const refresh = useCallback(async () => {
    try {
      const data = await fetchWorkspaceState()
      setState(data)
      setLoadError('')
      return data
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Unable to reach BranchVoice.')
      return null
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const effectivePhase: ComposerPhase = voice.listening
    ? 'listening'
    : voice.transcribing
      ? 'transcribing'
      : phase

  const submitCommand = useCallback(async (rawText: string, inputSource: InputSource, reuseId?: string) => {
    const trimmed = rawText.trim()
    if (!trimmed || busy) return
    const existing = retryRef.current
    const requestId =
      reuseId ??
      (existing && existing.text === trimmed && existing.source === inputSource
        ? existing.requestId
        : newRequestId())
    retryRef.current = { requestId, text: trimmed, source: inputSource }

    setBusy(true)
    setPhase('running')
    setNotice(null)
    try {
      const result = await sendCommand(trimmed, inputSource, requestId)
      retryRef.current = null
      if (result.pending) {
        setPhase('awaiting_approval')
        setSelection({ kind: 'approval', approval: result.pending })
        setNotice({
          kind: 'amber',
          message: `Waiting for your confirmation to complete #${result.pending.task.id}. Nothing changed yet.`,
        })
        await refresh()
      } else if (result.receipt) {
        const r = result.receipt
        setPhase('verified')
        setText('')
        setSource('text')
        setSelection({ kind: 'receipt', receipt: r })
        if (r.action === 'listed' && 'filter' in r.result) {
          setFilter(r.result.filter)
          setNotice({
            kind: 'ok',
            message: `Listed ${r.result.tasks.length} ${r.result.filter} ${r.result.tasks.length === 1 ? 'task' : 'tasks'}. Receipt #${r.id} saved.`,
          })
          navigate('tasks')
        } else if ('id' in r.result) {
          setNotice({
            kind: 'ok',
            message: `Created #${r.result.id} · ${r.result.title}. Receipt #${r.id} saved.`,
          })
        }
        await refresh()
      }
    } catch (err) {
      setPhase('failed')
      if (err instanceof WorkspaceApiError) {
        if (err.info.choices && err.info.choices.length > 1) {
          retryRef.current = null
          setSelection({
            kind: 'choices',
            command: trimmed,
            choices: err.info.choices,
            message: err.info.message,
          })
          setNotice({ kind: 'amber', message: err.info.message })
        } else if (err.info.network) {
          setNotice({
            kind: 'error',
            message: `${err.info.message} Retrying will reuse the same request ID so nothing duplicates.`,
            retry: () => void submitCommand(trimmed, inputSource, requestId),
          })
        } else {
          retryRef.current = null
          setNotice({ kind: 'error', message: err.info.message })
        }
      } else {
        setNotice({ kind: 'error', message: 'Command failed. Check the task list before retrying.' })
      }
    } finally {
      setBusy(false)
    }
  }, [busy, navigate, refresh])

  const handleRequestComplete = useCallback((task: TaskItem) => {
    void submitCommand(`Complete task #${task.id}`, 'text')
  }, [submitCommand])

  const handleDecide = useCallback(async (token: string, decision: 'confirm' | 'cancel') => {
    if (busy) return
    setBusy(true)
    try {
      const result = await sendDecision(token, decision)
      if (result.cancelled) {
        setPhase('idle')
        setSelection(null)
        setText('')
        setSource('text')
        setNotice({ kind: 'info', message: 'Cancelled. Task remains open.' })
      } else if (result.receipt && 'id' in result.receipt.result) {
        setPhase('verified')
        setText('')
        setSource('text')
        setSelection({ kind: 'receipt', receipt: result.receipt })
        setNotice({
          kind: 'ok',
          message: `Verified completion of #${result.receipt.result.id} · ${result.receipt.result.title}. Receipt #${result.receipt.id} saved.`,
        })
      }
    } catch (err) {
      setPhase('failed')
      setNotice({
        kind: 'error',
        message: err instanceof Error ? err.message : 'Decision failed. Refresh to check the saved state.',
      })
      if (selection?.kind === 'approval') setSelection(null)
    } finally {
      await refresh()
      setBusy(false)
    }
  }, [busy, refresh, selection])

  const handleCancelInput = useCallback(() => {
    voice.cancel()
    retryRef.current = null
    setText('')
    setSource('text')
    setPhase('idle')
    setNotice(null)
  }, [voice])

  const handleExample = useCallback((example: string) => {
    voice.cancel()
    retryRef.current = null
    setText(example)
    setSource('text')
    setPhase('review')
    textareaRef.current?.focus()
  }, [voice])

  const tasks = state?.tasks ?? []
  const pending = state?.pending ?? []
  const openCount = tasks.filter(t => t.status === 'open').length
  const summaryText = state
    ? `${openCount} open ${openCount === 1 ? 'task' : 'tasks'} · ${pending.length} waiting for you`
    : loadError
      ? 'Local backend unreachable'
      : 'Loading workspace…'

  const headerMeta: Record<NavRoute, { eyebrow: string; title: string; subtitle: string }> = {
    today: { eyebrow: formatTodayDate(), title: 'Today', subtitle: summaryText },
    agent: {
      eyebrow: 'Phase 4 durable engine',
      title: 'Agent',
      subtitle: 'Multi-step plans, deterministic policy gate, owner approvals, and verified receipts',
    },
    tasks: { eyebrow: 'Task ledger', title: 'Tasks', subtitle: summaryText },
    approvals: {
      eyebrow: 'Decision queue',
      title: 'Approvals',
      subtitle: pending.length ? `${pending.length} pending confirmation · expires automatically in 5 min` : 'Nothing waiting for your decision',
    },
    history: {
      eyebrow: 'Audit log',
      title: 'History',
      subtitle: state ? `${state.total_receipts} verified ${state.total_receipts === 1 ? 'receipt' : 'receipts'} stored locally` : 'Loading receipts…',
    },
    eval: {
      eyebrow: 'Phase 3.5 verification',
      title: 'Eval lab',
      subtitle: 'Isolated 70-prompt regression suite (Batches A/B + Unseen 30) & real-microphone WER checks',
    },
    settings: {
      eyebrow: 'Preferences',
      title: 'Settings',
      subtitle: state?.config.cost_label ?? 'Local configuration and status',
    },
  }

  const head = headerMeta[route]

  return (
    <div className={`bv-shell ${route === 'agent' || route === 'eval' ? 'no-inspector' : ''}`}>
      <a className="bv-skip" href="#bv-main-content">Skip to main content</a>
      <Sidebar
        route={route}
        pendingCount={pending.length}
        config={state?.config ?? null}
        onNavigate={navigate}
      />

      <main className="bv-main" id="bv-main-content" tabIndex={-1}>
        <div className="bv-page-header">
          <div>
            <p className="bv-date-label">{head.eyebrow}</p>
            <h1 className="bv-h1">{head.title}</h1>
            <p className="bv-summary tabular">{head.subtitle}</p>
          </div>
          <div className="bv-header-actions">
            <button
              type="button"
              className="bv-icon-btn"
              aria-label="Refresh workspace"
              onClick={() => void refresh()}
            >
              <RefreshCw size={17} aria-hidden="true" />
            </button>
          </div>
        </div>

        {loadError && (
          <div className="bv-banner error" role="alert" style={{ marginTop: 0, marginBottom: 16 }}>
            <div className="bv-banner-body">
              <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />
              <span>{loadError}</span>
            </div>
            <button type="button" className="bv-btn bv-btn-compact" onClick={() => void refresh()}>
              Retry
            </button>
          </div>
        )}

        {(route === 'today' || route === 'tasks') && (
          <Composer
            text={text}
            source={source}
            lang={lang}
            phase={effectivePhase}
            busy={busy}
            disabled={!state}
            voice={voice}
            isEmpty={tasks.length === 0}
            textareaRef={textareaRef}
            onTextChange={val => {
              setText(val)
              if (!val) {
                setSource('text')
                setPhase('idle')
                retryRef.current = null
              } else if (phase === 'verified' || phase === 'failed') {
                setPhase('idle')
              }
            }}
            onLangChange={setLang}
            onSubmit={() => void submitCommand(text, source)}
            onCancel={handleCancelInput}
            onExample={handleExample}
          />
        )}

        {notice && (
          <div
            className={`bv-banner ${notice.kind === 'info' ? '' : notice.kind}`}
            role={notice.kind === 'error' ? 'alert' : 'status'}
            aria-live="polite"
            id="bv-notice"
          >
            <div className="bv-banner-body">
              {notice.kind === 'ok' && <CheckCircle2 size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />}
              {notice.kind === 'error' && <AlertCircle size={18} style={{ flexShrink: 0, marginTop: 2 }} aria-hidden="true" />}
              <span>{notice.message}</span>
            </div>
            {notice.retry && (
              <button type="button" className="bv-btn bv-btn-compact" onClick={notice.retry}>
                Retry
              </button>
            )}
          </div>
        )}

        <div style={{ marginTop: route === 'tasks' ? 20 : 0 }}>
          {route === 'today' && (
            <TodayView
              tasks={tasks}
              pending={pending}
              selection={selection}
              busy={busy}
              onInspectApproval={item => setSelection({ kind: 'approval', approval: item })}
              onSelectTask={task => setSelection({ kind: 'task', task })}
              onRequestComplete={handleRequestComplete}
              onViewAllTasks={() => navigate('tasks')}
              onExample={handleExample}
            />
          )}

          {route === 'tasks' && (
            <TasksView
              tasks={tasks}
              filter={filter}
              selection={selection}
              busy={busy}
              onFilterChange={setFilter}
              onSelectTask={task => setSelection({ kind: 'task', task })}
              onRequestComplete={handleRequestComplete}
            />
          )}

          {route === 'approvals' && (
            <ApprovalsView
              pending={pending}
              busy={busy}
              onInspect={item => setSelection({ kind: 'approval', approval: item })}
              onDecide={(token, decision) => void handleDecide(token, decision)}
            />
          )}

          {route === 'history' && (
            <HistoryView
              initialReceipts={state?.receipts ?? []}
              selection={selection}
              onSelectReceipt={receipt => setSelection({ kind: 'receipt', receipt })}
            />
          )}

          {route === 'agent' && <AgentView defaultLang={lang} />}

          {route === 'eval' && <EvalLabView defaultLang={lang} />}

          {route === 'settings' && (
            <SettingsView
              theme={theme}
              lang={lang}
              config={state?.config ?? null}
              taskCount={tasks.length}
              receiptCount={state?.total_receipts ?? 0}
              onThemeChange={setTheme}
              onLangChange={setLang}
              onOpenEval={() => navigate('eval')}
            />
          )}
        </div>
      </main>

      {route !== 'agent' && route !== 'eval' && (
        <Inspector
          selection={selection}
          config={state?.config ?? null}
          busy={busy}
          onClose={() => setSelection(null)}
          onDecide={(token, decision) => void handleDecide(token, decision)}
          onRequestComplete={handleRequestComplete}
        />
      )}
    </div>
  )
}
