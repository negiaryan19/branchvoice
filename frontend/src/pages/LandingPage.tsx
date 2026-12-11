import { useEffect, useState } from 'react'
import { AudioLines, Check, Code2, FileText, GitBranch, LockKeyhole, Play, ShieldCheck } from 'lucide-react'
import { Globe } from '../components/product/Globe'
import { MarketingShell } from '../components/product/MarketingShell'
import { SpotlightCard } from '../components/motion/SpotlightCard'
import { COMMIT_A, COMMAND } from '../lib/demo'

const explanations = [
  { title: 'Say the part the diff can’t.', text: 'Explain the reason for the change and the edge case you want reviewed. English, Hinglish, or a mix of both.', icon: AudioLines },
  { title: 'See exactly what you approve.', text: 'Review the command and the pinned commit before approving. A moving branch must never move the evidence.', icon: LockKeyhole },
  { title: 'Give your reviewer the whole story.', text: 'Why. Closer look. Code changes. What was tested. Four editable blocks with a clear source for each.', icon: FileText },
]
export function LandingPage({ startDemo }: { startDemo: () => void }) {
  const [language, setLanguage] = useState<'Hinglish' | 'English'>('Hinglish')
  useEffect(() => {
    const followSection = () => {
      const section = new URLSearchParams(location.hash.split('?')[1]).get('section')
      if (section === 'workflow' || section === 'receipt') document.getElementById(section)?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
    }
    const timer = setTimeout(followSection, 50)
    addEventListener('hashchange',followSection)
    return () => { clearTimeout(timer); removeEventListener('hashchange',followSection) }
  }, [])
  return <MarketingShell><main id="main-content" className="landing-main" tabIndex={-1}>
    <section className="landing-hero">
      <div className="hero-copy"><p className="eyebrow"><span/>A CLEARER HANDOFF STARTS HERE</p><h1>Your branch.<br/><span>Your voice.</span></h1><p className="hero-description">You know why the code changed.<br/>Give your reviewer that context, too.</p><p className="hero-support">Turn English or Hinglish intent into a focused PR handoff—with a place for the exact commit, command, and honest test results.</p><div className="hero-actions"><a className="button button-primary" href="#/workspace">Open workspace</a><button className="button button-quiet" onClick={startDemo}><Play size={15}/>Try the sample handoff</button></div><p className="hero-footnote">Explore the local demo. No account needed.</p></div>
      <div className="hero-visual"><span className="visual-label">BRANCHVOICE / VOICE ENGINE</span><Globe/><div className="orb-label"><span className="status-dot"/>Your intent, in focus.</div><div className="orbit-caption"><span>EN + हि</span><span>VOICE → CONTEXT</span></div></div>
    </section>
    <SpotlightCard className="hero-command"><div className="command-icon"><AudioLines size={21}/></div><div><span className="eyebrow">SOUNDS LIKE YOU</span><p>{language === 'Hinglish' ? '“Redis lock add kiya. Token refresh wala case dekhna.”' : '“Added a Redis lock. Take a closer look at token refresh.”'}</p></div><div className="segmented" aria-label="Example language">{(['Hinglish','English'] as const).map(value => <button key={value} aria-pressed={language === value} onClick={() => setLanguage(value)}>{value}</button>)}</div></SpotlightCard>
    <div className="principle-strip"><span><GitBranch size={15}/>Commit-pinned context</span><span><ShieldCheck size={16}/>Explicit approval</span><span><FileText size={15}/>Editable by you</span><span><Code2 size={16}/>Built for developers</span></div>
    <section id="workflow" className="workflow-section"><div className="section-heading"><p className="eyebrow">THE WORKFLOW</p><h2>Less reconstructing.<br/>More understanding.</h2><p>A diff tells the reviewer what changed.<br/>Your voice tells them what matters.</p></div><div className="workflow-steps">{explanations.map(({title,text,icon: Icon},i) => <article key={title}><div className="workflow-step-symbol"><Icon size={22}/><span>0{i+1}</span></div><h3>{title}</h3><p>{text}</p></article>)}</div></section>
    <section id="receipt" className="receipt-section"><div className="section-heading"><p className="eyebrow">THE RESULT, WITHOUT THE GUESSWORK</p><h2>A useful PR.<br/><span>Not a wall of text.</span></h2><p>Keep the author’s explanation separate from the code and the execution evidence.</p><button className="button button-secondary" onClick={startDemo}>Explore the editable example</button></div><SpotlightCard className="receipt-example"><div className="panel-header"><span><FileText size={15}/>PR HANDOFF</span><span className="badge badge-neutral">Illustrative sample</span></div><div className="sample-block"><span className="sample-number">01</span><div><h3>Why</h3><p>Concurrent requests were refreshing the same token. A Redis lock coordinates the refresh.</p></div><span className="source-label">AUTHOR</span></div><div className="sample-block"><span className="sample-number">02</span><div><h3>Closer look</h3><p>Check what happens when the lock expires mid-request.</p></div><span className="source-label">AUTHOR</span></div><div className="sample-block"><span className="sample-number">03</span><div><h3>Code changes</h3><p>Refresh guard + concurrency tests.</p></div><span className="source-label">DIFF</span></div><div className="sample-block"><span className="sample-number">04</span><div><h3>What was tested</h3><code>{COMMAND}</code><p className="failure-text">14 passed · 1 failed · exit 1</p></div><span className="source-label">RECEIPT</span></div><div className="receipt-example-footer"><code><GitBranch size={12}/>{COMMIT_A.slice(0,7)}</code><span>Sample data · no tests executed</span></div></SpotlightCard></section>
    <section className="closing-section"><span className="closing-symbol"><Check size={22}/></span><h2>Make the next review<br/>a little more human.</h2><a className="button button-primary" href="#/workspace">Open your workspace</a><p>Private by default. Deliberate by design.</p></section>
  </main></MarketingShell>
}
