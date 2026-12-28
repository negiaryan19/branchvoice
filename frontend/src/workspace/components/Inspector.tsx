import { useEffect, useRef } from 'react'
import { ArrowRight, CheckCircle2, ShieldAlert, X } from 'lucide-react'
import type { InspectorSelection, ListedResult, RuntimeConfig, TaskItem } from '../types'

interface InspectorProps {
  selection: InspectorSelection
  config: RuntimeConfig | null
  busy: boolean
  onClose: () => void
  onDecide: (token: string, decision: 'confirm' | 'cancel') => void
  onRequestComplete: (task: TaskItem) => void
}

function formatClock(unixSeconds: number): string {
  return new Date(unixSeconds * 1000).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

function isListed(value: TaskItem | ListedResult): value is ListedResult {
  return 'filter' in value && Array.isArray(value.tasks)
}

export function Inspector({
  selection,
  config,
  busy,
  onClose,
  onDecide,
  onRequestComplete,
}: InspectorProps) {
  const keepOpenRef = useRef<HTMLButtonElement>(null)
  const focusedTokenRef = useRef<string | null>(null)
  const panelRef = useRef<HTMLElement>(null)

  // Always default focus to the safe control ("Keep open") once enabled when an approval opens.
  useEffect(() => {
    if (selection?.kind !== 'approval') {
      focusedTokenRef.current = null
      return
    }
    if (!busy && focusedTokenRef.current !== selection.approval.token) {
      keepOpenRef.current?.focus()
      focusedTokenRef.current = selection.approval.token
    }
  }, [selection, busy])

  // Escape dismisses inspector details (and cancels active approval sheet only via explicit close).
  useEffect(() => {
    if (!selection) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        onClose()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [selection, onClose])

  if (!selection) {
    return (
      <aside className="bv-inspector empty" aria-label="Action inspector">
        <div className="bv-inspector-head">
          <p className="bv-inspector-eyebrow">Inspector</p>
        </div>
        <div>
          <h2 className="bv-inspector-title">Nothing selected</h2>
          <p className="bv-muted" style={{ margin: '8px 0 0' }}>
            Select a task, pending approval, or receipt to inspect its exact target, state change, source, and verified output.
          </p>
        </div>
        <div className="bv-diff-box">
          <div className="bv-diff-row">
            <span className="bv-muted">Router</span>
            <strong>{config?.mode === 'claude' ? 'Claude · API' : 'Offline rules'}</strong>
          </div>
          <div className="bv-diff-row">
            <span className="bv-muted">Cost</span>
            <strong className="tabular">{config?.cost_label ?? '₹0 · local'}</strong>
          </div>
          <div className="bv-diff-row">
            <span className="bv-muted">Execution</span>
            <strong>Single-owner SQLite</strong>
          </div>
        </div>
      </aside>
    )
  }

  return (
    <>
      <div className="bv-sheet-backdrop" onClick={onClose} aria-hidden="true" />
      <aside
        ref={panelRef}
        className="bv-inspector"
        role={selection.kind === 'approval' ? 'dialog' : 'complementary'}
        aria-modal={selection.kind === 'approval' ? true : undefined}
        aria-label={
          selection.kind === 'approval'
            ? `Approval required for task #${selection.approval.task.id}`
            : 'Action inspector'
        }
        id="bv-inspector"
      >
        <div className="bv-inspector-head">
          <p
            className={`bv-inspector-eyebrow ${
              selection.kind === 'approval'
                ? 'amber'
                : selection.kind === 'receipt'
                  ? 'ok'
                  : ''
            }`}
          >
            {selection.kind === 'approval'
              ? 'Decision required'
              : selection.kind === 'receipt'
                ? 'Verified receipt'
                : selection.kind === 'choices'
                  ? 'Multiple matches'
                  : 'Task details'}
          </p>
          <button
            type="button"
            className="bv-icon-btn"
            aria-label="Close inspector"
            onClick={onClose}
          >
            <X size={18} aria-hidden="true" />
          </button>
        </div>

        {selection.kind === 'approval' && (
          <>
            <div>
              <h2 className="bv-inspector-title" id="bv-approval-preview">
                Complete #{selection.approval.task.id} · {selection.approval.task.title}
              </h2>
              <p className="bv-muted" style={{ margin: '8px 0 0' }}>
                This task is still open. Nothing changes until you confirm below.
              </p>
            </div>

            <div className="bv-diff-box" aria-label="Before and after state">
              <div className="bv-diff-row">
                <span className="bv-muted">Before</span>
                <span className="mono">open · v{selection.approval.task.version}</span>
              </div>
              <div className="bv-diff-row">
                <span className="bv-muted">
                  <ArrowRight size={14} style={{ verticalAlign: '-2px' }} aria-hidden="true" /> After
                </span>
                <strong className="mono">completed · v{selection.approval.task.version + 1}</strong>
              </div>
            </div>

            <dl className="bv-dl">
              <dt>Target</dt>
              <dd className="tabular">#{selection.approval.task.id}</dd>
              <dt>Title</dt>
              <dd>{selection.approval.task.title}</dd>
              <dt>Source</dt>
              <dd>{selection.approval.source === 'voice' ? 'Voice (reviewed)' : 'Typed text'}</dd>
              <dt>Expires</dt>
              <dd className="tabular">{formatClock(selection.approval.expires)}</dd>
              <dt>Cost</dt>
              <dd className="tabular">{config?.cost_label ?? '₹0 · local rules'}</dd>
            </dl>

            <div className="bv-inspector-actions">
              <button
                ref={keepOpenRef}
                type="button"
                id="bv-keep-open-btn"
                className="bv-btn"
                disabled={busy}
                onClick={() => onDecide(selection.approval.token, 'cancel')}
              >
                Keep open
              </button>
              <button
                type="button"
                id="bv-confirm-complete-btn"
                className="bv-btn bv-btn-primary"
                disabled={busy}
                onClick={() => onDecide(selection.approval.token, 'confirm')}
              >
                <ShieldAlert size={16} aria-hidden="true" />
                <span>{busy ? 'Verifying…' : `Complete #${selection.approval.task.id}`}</span>
              </button>
            </div>
          </>
        )}

        {selection.kind === 'receipt' && (() => {
          const r = selection.receipt
          const headline = isListed(r.result)
            ? `Listed ${r.result.tasks.length} ${r.result.filter} ${r.result.tasks.length === 1 ? 'task' : 'tasks'}`
            : `${r.action === 'created' ? 'Created' : 'Completed'} #${r.result.id} · ${r.result.title}`
          return (
            <>
              <div>
                <h2 className="bv-inspector-title" id="bv-receipt-title">
                  <CheckCircle2
                    size={18}
                    style={{ color: 'var(--ok)', verticalAlign: '-3px', marginRight: 6 }}
                    aria-hidden="true"
                  />
                  {headline}
                </h2>
                <p className="bv-muted" style={{ margin: '6px 0 0' }}>
                  Re-read from SQLite and committed atomically with this receipt.
                </p>
              </div>
              <dl className="bv-dl">
                <dt>Receipt ID</dt>
                <dd className="tabular">#{r.id}</dd>
                <dt>Action</dt>
                <dd>{r.action}</dd>
                <dt>Source</dt>
                <dd>{r.source === 'voice' ? 'Voice (reviewed)' : 'Typed text'}</dd>
                <dt>Recorded</dt>
                <dd className="tabular">{formatClock(r.recorded)}</dd>
              </dl>
              <details className="bv-details">
                <summary>Technical details (raw JSON)</summary>
                <pre className="bv-pre">{JSON.stringify(r, null, 2)}</pre>
              </details>
            </>
          )
        })()}

        {selection.kind === 'task' && (
          <>
            <div>
              <h2 className="bv-inspector-title">
                #{selection.task.id} · {selection.task.title}
              </h2>
              <p className="bv-muted" style={{ margin: '6px 0 0' }}>
                {selection.task.status === 'open'
                  ? 'Open task. Requesting completion creates a five-minute confirmation preview.'
                  : 'Verified completed task.'}
              </p>
            </div>
            <dl className="bv-dl">
              <dt>Status</dt>
              <dd>{selection.task.status}</dd>
              <dt>Version</dt>
              <dd className="tabular">v{selection.task.version}</dd>
            </dl>
            {selection.task.status === 'open' && (
              <div className="bv-inspector-actions">
                <button
                  type="button"
                  className="bv-btn bv-btn-primary"
                  disabled={busy}
                  onClick={() => onRequestComplete(selection.task)}
                >
                  Request completion for #{selection.task.id}
                </button>
              </div>
            )}
          </>
        )}

        {selection.kind === 'choices' && (
          <>
            <div>
              <h2 className="bv-inspector-title">Choose which task to complete</h2>
              <p className="bv-muted" style={{ margin: '8px 0 0' }}>
                {selection.message}
              </p>
            </div>
            <div className="bv-choice-list">
              {selection.choices.map(task => (
                <button
                  key={task.id}
                  type="button"
                  className="bv-btn"
                  style={{ justifyContent: 'space-between' }}
                  disabled={busy}
                  onClick={() => onRequestComplete(task)}
                >
                  <span>Complete #{task.id} · {task.title}</span>
                  <span className="bv-small tabular">v{task.version}</span>
                </button>
              ))}
            </div>
          </>
        )}
      </aside>
    </>
  )
}
