export function Brand({ compact = false }: { compact?: boolean }) {
  return <a className="brand" href="#/" aria-label="BranchVoice home">
    <svg className="brand-symbol" width="31" height="31" viewBox="0 0 32 32" fill="none" aria-hidden="true">
      <path d="M8 25V7m0 12c10 0 10-5 10-12" stroke="currentColor" strokeWidth="2" strokeLinecap="round"/>
      <circle cx="8" cy="7" r="3" fill="var(--canvas)" stroke="currentColor" strokeWidth="2"/>
      <circle cx="8" cy="25" r="3" fill="var(--canvas)" stroke="currentColor" strokeWidth="2"/>
      <path d="M23 11v10m4-7v4m-8-4v4" stroke="var(--emerald)" strokeWidth="2" strokeLinecap="round"/>
    </svg>
    {!compact && <span>BranchVoice<span className="brand-period">.</span></span>}
  </a>
}
