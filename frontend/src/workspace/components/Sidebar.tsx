import {
  Bot,
  CheckSquare,
  Clock,
  FlaskConical,
  GitBranch,
  Home,
  Settings,
  ShieldAlert,
} from 'lucide-react'
import { BrandMark } from './BrandMark'
import type { NavRoute, RuntimeConfig } from '../types'

interface SidebarProps {
  route: NavRoute
  pendingCount: number
  config: RuntimeConfig | null
  onNavigate: (route: NavRoute) => void
}

const DESKTOP_ITEMS: { id: NavRoute; label: string; icon: typeof Home }[] = [
  { id: 'today', label: 'Today', icon: Home },
  { id: 'agent', label: 'Agent', icon: Bot },
  { id: 'tasks', label: 'Tasks', icon: CheckSquare },
  { id: 'approvals', label: 'Approvals', icon: ShieldAlert },
  { id: 'history', label: 'History', icon: Clock },
  { id: 'eval', label: 'Eval lab', icon: FlaskConical },
  { id: 'settings', label: 'Settings', icon: Settings },
]

const MOBILE_ITEMS: { id: NavRoute; label: string; icon: typeof Home }[] = [
  { id: 'today', label: 'Today', icon: Home },
  { id: 'agent', label: 'Agent', icon: Bot },
  { id: 'tasks', label: 'Tasks', icon: CheckSquare },
  { id: 'approvals', label: 'Approvals', icon: ShieldAlert },
  { id: 'settings', label: 'Settings', icon: Settings },
]

export function Sidebar({ route, pendingCount, config, onNavigate }: SidebarProps) {
  const isClaude = config?.mode === 'claude'
  const modeLabel = !config
    ? 'Connecting…'
    : isClaude
      ? 'Claude · API'
      : 'Offline rules'

  return (
    <>
      <aside className="bv-sidebar" aria-label="Workspace navigation">
        <a
          className="bv-brand-row"
          href="/today"
          onClick={e => {
            e.preventDefault()
            onNavigate('today')
          }}
        >
          <BrandMark size={30} />
          <div>
            <span className="bv-brand-name">BranchVoice</span>
            <span className="bv-brand-sub">Personal workspace</span>
          </div>
        </a>

        <nav className="bv-nav" aria-label="Primary">
          {DESKTOP_ITEMS.map(item => {
            const Icon = item.icon
            const active = route === item.id
            return (
              <button
                key={item.id}
                type="button"
                className="bv-nav-btn"
                aria-current={active ? 'page' : undefined}
                onClick={() => onNavigate(item.id)}
              >
                <Icon size={18} strokeWidth={1.9} aria-hidden="true" />
                <span>{item.label}</span>
                {item.id === 'approvals' && pendingCount > 0 && (
                  <span className="bv-nav-count tabular" aria-label={`${pendingCount} waiting for approval`}>
                    {pendingCount}
                  </span>
                )}
              </button>
            )
          })}
        </nav>

        <div className="bv-sidebar-foot">
          {config?.pr_url && (
            <a className="bv-nav-btn" href={config.pr_url}>
              <GitBranch size={17} strokeWidth={1.9} aria-hidden="true" />
              <span>Developer</span>
            </a>
          )}
          <div className={`bv-mode-pill ${isClaude ? 'live' : ''}`} id="bv-mode-badge">
            <span className="bv-mode-dot" aria-hidden="true" />
            <span>{modeLabel}</span>
          </div>
        </div>
      </aside>

      <header className="bv-mobile-bar">
        <a
          className="bv-brand-row"
          style={{ padding: 0 }}
          href="/today"
          onClick={e => {
            e.preventDefault()
            onNavigate('today')
          }}
        >
          <BrandMark size={26} />
          <span className="bv-brand-name" style={{ fontSize: 16 }}>BranchVoice</span>
        </a>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <button
            type="button"
            className="bv-btn bv-btn-compact bv-btn-ghost"
            onClick={() => onNavigate('eval')}
            aria-label="Open Eval lab"
          >
            <FlaskConical size={16} aria-hidden="true" />
            <span>Eval</span>
          </button>
          <span className={`bv-mode-pill ${isClaude ? 'live' : ''}`} style={{ padding: '4px 8px', fontSize: 11.5 }}>
            <span className="bv-mode-dot" aria-hidden="true" />
            <span>{isClaude ? 'Claude' : 'Rules'}</span>
          </span>
        </div>
      </header>

      <nav className="bv-bottom-nav" aria-label="Mobile navigation">
        {MOBILE_ITEMS.map(item => {
          const Icon = item.icon
          const active = route === item.id
          return (
            <button
              key={item.id}
              type="button"
              className="bv-bottom-btn"
              aria-current={active ? 'page' : undefined}
              onClick={() => onNavigate(item.id)}
            >
              <Icon size={18} strokeWidth={1.9} aria-hidden="true" />
              <span>{item.label}</span>
              {item.id === 'approvals' && pendingCount > 0 && (
                <span className="bv-bottom-dot" aria-hidden="true" />
              )}
            </button>
          )
        })}
      </nav>
    </>
  )
}
