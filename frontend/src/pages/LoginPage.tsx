import { useState, type FormEvent } from 'react'
import { Check, LockKeyhole } from 'lucide-react'
import { Globe } from '../components/product/Globe'
import { MarketingShell } from '../components/product/MarketingShell'
import { SpotlightCard } from '../components/motion/SpotlightCard'
export function LoginPage({ enter }: { enter: (name: string) => void }) {
  const [name,setName] = useState('')
  const submit = (event: FormEvent) => { event.preventDefault(); enter(name) }
  return <MarketingShell><main id="main-content" className="login-main" tabIndex={-1}>
    <section className="login-story"><p className="eyebrow">BRANCHVOICE STUDIO</p><h1>Good context.<br/><span>Better reviews.</span></h1><div className="login-globe"><Globe/></div><div className="login-principles"><span><Check size={15}/>Your words stay editable.</span><span><Check size={15}/>Every result has a source.</span><span><Check size={15}/>Every action is yours to approve.</span></div></section>
    <SpotlightCard className="login-card"><span className="badge badge-neutral">Local demo profile</span><h2>Make yourself<br/>at home.</h2><p>Explore the sample workflow with a name for this browser session.</p><form onSubmit={submit}><label htmlFor="display-name">Display name <span>Optional</span></label><input id="display-name" value={name} onChange={event => setName(event.target.value)} placeholder="e.g. Aryan" maxLength={60} autoComplete="given-name"/><button className="button button-primary" type="submit">Continue to workspace</button></form><div className="divider-label"><span/>or<span/></div><button className="button button-secondary" onClick={() => enter('')}>Explore as a guest</button><div className="login-note"><LockKeyhole size={15}/><p>This is a local preview, not an account sign-in. GitHub OAuth is not connected.</p></div></SpotlightCard>
  </main></MarketingShell>
}
