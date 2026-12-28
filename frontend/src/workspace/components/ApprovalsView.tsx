import { ShieldCheck } from 'lucide-react'
import type { PendingApproval } from '../types'

interface ApprovalsViewProps {
  pending: PendingApproval[]
  busy: boolean
  onInspect: (item: PendingApproval) => void
  onDecide: (token: string, decision: 'confirm' | 'cancel') => void
}

function formatClock(unixSeconds: number): string {
  return new Date(unixSeconds * 1000).toLocaleTimeString([], {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function ApprovalsView({ pending, busy, onInspect, onDecide }: ApprovalsViewProps) {
  if (pending.length === 0) {
    return (
      <div className="bv-card bv-empty">
        <ShieldCheck size={28} style={{ color: 'var(--accent)', marginBottom: 8 }} aria-hidden="true" />
        <h3>No decisions waiting</h3>
        <p>When you ask to complete a task, its exact ID, title, before/after state, and expiry will appear here before anything changes.</p>
      </div>
    )
  }

  return (
    <div className="bv-attention-list">
      {pending.map(item => (
        <article className="bv-attention-card" key={item.token}>
          <div>
            <span className="bv-attention-meta tabular">
              #{item.task.id} · open v{item.task.version} → completed v{item.task.version + 1} · expires {formatClock(item.expires)} · {item.source}
            </span>
            <p className="bv-attention-title">{item.task.title}</p>
            <button
              type="button"
              className="bv-btn bv-btn-compact bv-btn-ghost"
              style={{ paddingLeft: 0 }}
              onClick={() => onInspect(item)}
            >
              Inspect full preview
            </button>
          </div>
          <div className="bv-attention-actions">
            <button
              type="button"
              className="bv-btn"
              disabled={busy}
              onClick={() => onDecide(item.token, 'cancel')}
            >
              Keep open
            </button>
            <button
              type="button"
              className="bv-btn bv-btn-primary"
              disabled={busy}
              onClick={() => onDecide(item.token, 'confirm')}
            >
              Complete #{item.task.id}
            </button>
          </div>
        </article>
      ))}
    </div>
  )
}
