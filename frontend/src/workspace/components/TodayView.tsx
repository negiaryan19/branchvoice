import { Check, CheckCircle2, ShieldAlert } from 'lucide-react'
import type { InspectorSelection, PendingApproval, TaskItem } from '../types'

interface TodayViewProps {
  tasks: TaskItem[]
  pending: PendingApproval[]
  selection: InspectorSelection
  busy: boolean
  onInspectApproval: (approval: PendingApproval) => void
  onSelectTask: (task: TaskItem) => void
  onRequestComplete: (task: TaskItem) => void
  onViewAllTasks: () => void
  onExample: (command: string) => void
}

function formatClock(unixSeconds: number): string {
  return new Date(unixSeconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function TodayView({
  tasks,
  pending,
  selection,
  busy,
  onInspectApproval,
  onSelectTask,
  onRequestComplete,
  onViewAllTasks,
  onExample,
}: TodayViewProps) {
  const openTasks = tasks.filter(t => t.status === 'open')
  const previewTasks = openTasks.slice(0, 6)

  return (
    <>
      {pending.length > 0 && (
        <section className="bv-section" aria-label="Decisions needing attention">
          <div className="bv-section-head">
            <h2 className="bv-h2">Waiting for you</h2>
            <span className="bv-status-text amber tabular">
              <ShieldAlert size={15} aria-hidden="true" />
              {pending.length} pending
            </span>
          </div>
          <div className="bv-attention-list">
            {pending.map(item => (
              <div className="bv-attention-card" key={item.token}>
                <div>
                  <span className="bv-attention-meta tabular">
                    #{item.task.id} · expires {formatClock(item.expires)} · {item.source}
                  </span>
                  <p className="bv-attention-title">Complete “{item.task.title}”?</p>
                </div>
                <div className="bv-attention-actions">
                  <button
                    type="button"
                    className="bv-btn bv-btn-amber"
                    disabled={busy}
                    onClick={() => onInspectApproval(item)}
                  >
                    Review
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section className="bv-section" aria-label="Open tasks">
        <div className="bv-section-head">
          <h2 className="bv-h2">Open tasks</h2>
          {tasks.length > 0 && (
            <button type="button" className="bv-btn bv-btn-compact bv-btn-ghost" onClick={onViewAllTasks}>
              View all ({tasks.length})
            </button>
          )}
        </div>

        <div className="bv-card">
          {previewTasks.length > 0 ? (
            <ul className="bv-task-list">
              {previewTasks.map(task => {
                const isSelected = selection?.kind === 'task' && selection.task.id === task.id
                return (
                  <li
                    key={task.id}
                    className={`bv-task-row ${isSelected ? 'selected' : ''}`}
                    onClick={() => onSelectTask(task)}
                  >
                    <span className="bv-task-id tabular">#{task.id}</span>
                    <div className="bv-task-main">
                      <span className="bv-task-title">{task.title}</span>
                    </div>
                    <button
                      type="button"
                      className="bv-btn bv-btn-compact"
                      disabled={busy}
                      aria-label={`Complete task #${task.id} ${task.title}`}
                      onClick={e => {
                        e.stopPropagation()
                        onRequestComplete(task)
                      }}
                    >
                      <Check size={14} aria-hidden="true" />
                      <span>Complete</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          ) : (
            <div className="bv-empty">
              {tasks.length === 0 ? (
                <>
                  <h3>Start with one real task</h3>
                  <p>Type or speak a command above in English or Roman Hinglish. Every completion waits for your confirmation.</p>
                  <button
                    type="button"
                    className="bv-btn bv-btn-compact"
                    onClick={() => onExample('Add task Buy milk')}
                  >
                    Load “Add task Buy milk”
                  </button>
                </>
              ) : (
                <>
                  <h3>
                    <CheckCircle2
                      size={18}
                      style={{ color: 'var(--ok)', verticalAlign: '-3px', marginRight: 6 }}
                      aria-hidden="true"
                    />
                    All tasks completed
                  </h3>
                  <p>You have {tasks.length} verified completed {tasks.length === 1 ? 'task' : 'tasks'} in this workspace.</p>
                  <button type="button" className="bv-btn bv-btn-compact" onClick={onViewAllTasks}>
                    Review completed tasks
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      </section>
    </>
  )
}
