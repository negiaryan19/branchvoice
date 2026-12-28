import { useEffect, useState } from 'react'
import { Search } from 'lucide-react'
import { searchReceipts } from '../api'
import type { InspectorSelection, ListedResult, Receipt, TaskItem } from '../types'

interface HistoryViewProps {
  initialReceipts: Receipt[]
  selection: InspectorSelection
  onSelectReceipt: (receipt: Receipt) => void
}

function isListed(value: TaskItem | ListedResult): value is ListedResult {
  return 'filter' in value && Array.isArray(value.tasks)
}

function formatClock(unixSeconds: number): string {
  return new Date(unixSeconds * 1000).toLocaleString([], {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function HistoryView({ initialReceipts, selection, onSelectReceipt }: HistoryViewProps) {
  const [query, setQuery] = useState('')
  const [action, setAction] = useState<'all' | 'created' | 'listed' | 'completed'>('all')
  const [source, setSource] = useState<'all' | 'text' | 'voice'>('all')
  const [receipts, setReceipts] = useState<Receipt[]>(initialReceipts)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    setReceipts(initialReceipts)
  }, [initialReceipts])

  useEffect(() => {
    let active = true
    const timer = setTimeout(() => {
      setLoading(true)
      setError('')
      searchReceipts({ q: query.trim(), action, source, limit: 150 })
        .then(res => {
          if (active) setReceipts(res.receipts)
        })
        .catch(err => {
          if (active) setError(err instanceof Error ? err.message : 'Failed to load receipts.')
        })
        .finally(() => {
          if (active) setLoading(false)
        })
    }, 150)
    return () => {
      active = false
      clearTimeout(timer)
    }
  }, [query, action, source])

  return (
    <section aria-label="Receipt history">
      <div className="bv-filter-bar">
        <div style={{ position: 'relative', flex: '1 1 220px', display: 'flex' }}>
          <Search
            size={16}
            aria-hidden="true"
            style={{
              position: 'absolute',
              left: 12,
              top: '50%',
              transform: 'translateY(-50%)',
              color: 'var(--ink-quiet)',
              pointerEvents: 'none',
            }}
          />
          <input
            type="search"
            className="bv-input"
            style={{ paddingLeft: 38 }}
            aria-label="Search receipts"
            placeholder="Search by task title, receipt ID, or action…"
            value={query}
            onChange={e => setQuery(e.target.value)}
          />
        </div>

        <select
          className="bv-select"
          aria-label="Filter by action"
          value={action}
          onChange={e => setAction(e.target.value as typeof action)}
        >
          <option value="all">All actions</option>
          <option value="created">Created</option>
          <option value="completed">Completed</option>
          <option value="listed">Listed</option>
        </select>

        <select
          className="bv-select"
          aria-label="Filter by source"
          value={source}
          onChange={e => setSource(e.target.value as typeof source)}
        >
          <option value="all">All sources</option>
          <option value="text">Typed text</option>
          <option value="voice">Voice</option>
        </select>
      </div>

      {error && (
        <div className="bv-banner error" role="alert" style={{ marginBottom: 12 }}>
          <span>{error}</span>
        </div>
      )}

      <div className="bv-card">
        {loading && receipts.length === 0 ? (
          <div className="bv-empty"><p>Searching receipts…</p></div>
        ) : receipts.length === 0 ? (
          <div className="bv-empty">
            <h3>No matching receipts</h3>
            <p>Verified creates, list reads, and confirmed completions are recorded permanently in SQLite.</p>
          </div>
        ) : (
          <div>
            {receipts.map(r => {
              const label = isListed(r.result)
                ? `Listed ${r.result.tasks.length} · ${r.result.filter}`
                : `${r.action === 'created' ? 'Created' : 'Completed'} #${r.result.id} · ${r.result.title}`
              const isSelected = selection?.kind === 'receipt' && selection.receipt.id === r.id
              return (
                <button
                  key={r.id}
                  type="button"
                  className={`bv-receipt-row ${isSelected ? 'selected' : ''}`}
                  onClick={() => onSelectReceipt(r)}
                >
                  <div style={{ minWidth: 0 }}>
                    <div className="bv-task-title">{label}</div>
                    <div className="bv-small tabular">
                      Receipt #{r.id} · {r.source} · {formatClock(r.recorded)}
                    </div>
                  </div>
                  <span className={`bv-status-text ${r.action === 'completed' ? 'ok' : ''}`}>
                    {r.action}
                  </span>
                </button>
              )
            })}
          </div>
        )}
      </div>
    </section>
  )
}
