import { ExternalLink, Monitor, Moon, Sun } from 'lucide-react'
import type { RuntimeConfig, SpeechLang, ThemePreference } from '../types'

interface SettingsViewProps {
  theme: ThemePreference
  lang: SpeechLang
  config: RuntimeConfig | null
  taskCount: number
  receiptCount: number
  onThemeChange: (theme: ThemePreference) => void
  onLangChange: (lang: SpeechLang) => void
  onOpenEval: () => void
}

export function SettingsView({
  theme,
  lang,
  config,
  taskCount,
  receiptCount,
  onThemeChange,
  onLangChange,
  onOpenEval,
}: SettingsViewProps) {
  return (
    <div className="bv-settings-grid">
      <section className="bv-card bv-card-pad" aria-label="Appearance and voice">
        <h2 className="bv-h2" style={{ marginBottom: 10 }}>Appearance & input</h2>
        <div className="bv-setting-row">
          <div>
            <strong>Theme</strong>
            <div className="bv-small">Follows your OS setting or stays fixed in light or dark mode.</div>
          </div>
          <div className="bv-tabs" role="group" aria-label="Theme preference">
            {([
              { id: 'system', label: 'System', icon: Monitor },
              { id: 'light', label: 'Light', icon: Sun },
              { id: 'dark', label: 'Dark', icon: Moon },
            ] as const).map(opt => {
              const Icon = opt.icon
              return (
                <button
                  key={opt.id}
                  type="button"
                  className="bv-tab"
                  aria-pressed={theme === opt.id}
                  onClick={() => onThemeChange(opt.id)}
                  style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
                >
                  <Icon size={14} aria-hidden="true" />
                  <span>{opt.label}</span>
                </button>
              )
            })}
          </div>
        </div>

        <div className="bv-setting-row">
          <div>
            <strong>Default speech language</strong>
            <div className="bv-small">Use EN · India for Roman Hinglish commands.</div>
          </div>
          <select
            className="bv-select"
            aria-label="Default speech language"
            value={lang}
            onChange={e => onLangChange(e.target.value as SpeechLang)}
          >
            <option value="en-IN">EN · India</option>
            <option value="hi-IN">हिन्दी (Devanagari)</option>
          </select>
        </div>
      </section>

      <section className="bv-card bv-card-pad" aria-label="Provider status">
        <h2 className="bv-h2" style={{ marginBottom: 10 }}>Routing & provider status</h2>
        <p className="bv-small" style={{ margin: '0 0 12px' }}>
          Secret values are never sent to the browser. Only configuration presence is reported.
        </p>
        <div className="bv-setting-row">
          <div>
            <strong>Active task router</strong>
            <div className="bv-small">Set <code className="mono">BRANCHVOICE_TASK_MODE</code> on the server to switch.</div>
          </div>
          <span className={`bv-status-text ${config?.mode === 'claude' ? 'amber' : 'ok'}`}>
            {config ? (config.mode === 'claude' ? `Claude · ${config.model ?? 'configured'}` : 'Offline rules') : 'Connecting…'}
          </span>
        </div>
        <div className="bv-setting-row">
          <div>
            <strong>Anthropic API key</strong>
            <div className="bv-small">Server environment variable presence only.</div>
          </div>
          <span className="bv-status-text">
            {config ? (config.anthropic_key_configured ? 'Configured (hidden)' : 'Not configured') : '—'}
          </span>
        </div>
        <div className="bv-setting-row">
          <div>
            <strong>Local SQLite ledger</strong>
            <div className="bv-small">Single-owner loopback storage (<code className="mono">.branchvoice/branchvoice.sqlite3</code>).</div>
          </div>
          <span className="bv-small tabular">
            {taskCount} {taskCount === 1 ? 'task' : 'tasks'} · {receiptCount} {receiptCount === 1 ? 'receipt' : 'receipts'}
          </span>
        </div>
        <div className="bv-setting-row">
          <div>
            <strong>Cloud & integrations</strong>
            <div className="bv-small">Cloud watchers, Gmail, Calendar, Telegram, and macOS companion stay disabled until their gates pass.</div>
          </div>
          <span className="bv-status-text">Local mode only</span>
        </div>
      </section>

      <section className="bv-card bv-card-pad" aria-label="Developer tools">
        <h2 className="bv-h2" style={{ marginBottom: 10 }}>Developer & verification</h2>
        <div className="bv-setting-row">
          <div>
            <strong>Evaluation lab</strong>
            <div className="bv-small">Run the isolated 40-prompt suite and real-microphone WER checks without touching your tasks.</div>
          </div>
          <button type="button" className="bv-btn bv-btn-compact" onClick={onOpenEval}>
            Open Eval lab
          </button>
        </div>
        {config?.pr_url && (
          <div className="bv-setting-row">
            <div>
              <strong>PR workspace</strong>
              <div className="bv-small">Original local Git diff and check approval workflow.</div>
            </div>
            <a className="bv-btn bv-btn-compact" href={config.pr_url} style={{ textDecoration: 'none' }}>
              <span>Open PR workspace</span>
              <ExternalLink size={14} aria-hidden="true" />
            </a>
          </div>
        )}
        <div className="bv-setting-row">
          <div>
            <strong>Lightweight Python fallback</strong>
            <div className="bv-small">Standalone HTML task desk requiring no Node build.</div>
          </div>
          <a className="bv-btn bv-btn-compact" href={config?.lite_url ?? '/tasks/lite'} style={{ textDecoration: 'none' }}>
            <span>Open lite desk</span>
            <ExternalLink size={14} aria-hidden="true" />
          </a>
        </div>
      </section>
    </div>
  )
}
