import { Check, CheckCircle2 } from 'lucide-react'
import type { InspectorSelection, TaskFilter, TaskItem } from '../types'

interface TasksViewProps {
  tasks: TaskItem[]
  filter: TaskFilter
  selection: InspectorSelection
  busy: boolean
  onFilterChange: (filter: TaskFilter) => void
  onSelectTask: (task: TaskItem) => void
  onRequestComplete: (task: TaskItem) => void
}

export function TasksView({
  tasks,
  filter,
  selection,
  busy,
  onFilterChange,
  onSelectTask,
  onRequestComplete,
}: TasksViewProps) {
  const filtered = tasks.filter(task => filter === 'all' || task.status === filter)

  return (
    <section className="bv-section" style={{ marginTop: 0 }} aria-label="Task list">
      <div className="bv-section-head">
        <div className="bv-tabs" role="group" aria-label="Filter tasks">
          {(['all', 'open', 'completed'] as TaskFilter[]).map(tab => (
            <button
              key={tab}
              type="button"
              className="bv-tab"
              aria-pressed={filter === tab}
              onClick={() => onFilterChange(tab)}
            >
              {tab === 'all' ? `All (${tasks.length})` : tab === 'open' ? `Open (${tasks.filter(t => t.status === 'open').length})` : `Completed (${tasks.filter(t => t.status === 'completed').length})`}
            </button>
          ))}
        </div>
      </div>

      <div className="bv-card">
        {filtered.length > 0 ? (
          <ul className="bv-task-list">
            {filtered.map(task => {
              const done = task.status === 'completed'
              const isSelected = selection?.kind === 'task' && selection.task.id === task.id
              return (
                <li
                  key={task.id}
                  className={`bv-task-row ${done ? 'done' : ''} ${isSelected ? 'selected' : ''}`}
                  onClick={() => onSelectTask(task)}
                >
                  <span className="bv-task-id tabular">#{task.id}</span>
                  <div className="bv-task-main">
                    <span className="bv-task-title">{task.title}</span>
                    <div>
                      <span className={`bv-status-text tabular ${done ? 'ok' : ''}`}>
                        {done && <CheckCircle2 size={13} aria-hidden="true" />}
                        {done ? 'Completed' : 'Open'} · v{task.version}
                      </span>
                    </div>
                  </div>
                  {!done && (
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
                  )}
                </li>
              )
            })}
          </ul>
        ) : (
          <div className="bv-empty">
            <h3>No tasks in this view</h3>
            <p>
              {tasks.length === 0
                ? 'Use the composer on Today to add your first task.'
                : 'Switch tabs above to see other tasks.'}
            </p>
          </div>
        )}
      </div>
    </section>
  )
}
