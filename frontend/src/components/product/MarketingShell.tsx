import type { ReactNode } from 'react'
import { Brand } from './Brand'
import { SkipLink } from './SkipLink'
export function MarketingShell({ children }: { children: ReactNode }) {
  return <div className="marketing-shell">
    <SkipLink/>
    <header className="marketing-nav"><Brand/><nav aria-label="Main navigation"><a href="#/?section=workflow">Workflow</a><a href="#/?section=receipt">Sample receipt</a><a href="https://github.com/negiaryan19/branchvoice#readme" target="_blank" rel="noreferrer">Docs</a></nav><div className="nav-actions"><a className="text-link" href="#/login">Enter studio</a><a className="button button-primary button-small" href="#/workspace">Open workspace</a></div></header>
    {children}
    <footer className="marketing-footer"><Brand/><span>English + Hinglish. Intent + evidence.</span><a href="https://github.com/negiaryan19/branchvoice" target="_blank" rel="noreferrer">View on GitHub</a></footer>
  </div>
}
