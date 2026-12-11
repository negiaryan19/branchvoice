import { useState } from 'react'
import { Check, Copy, FileText, Save } from 'lucide-react'
import { draftMarkdown, type Draft, type SampleRun } from '../../lib/demo'
const blocks: { key: keyof Draft; title: string; source: string }[] = [
  { key: 'why', title: 'Why', source: 'Your intent' },
  { key: 'closerLook', title: 'Closer Look', source: 'Your review note' },
  { key: 'codeChanges', title: 'Code Changes', source: 'Sample diff' },
  { key: 'tested', title: 'What Was Tested', source: 'Sample receipt' },
]
export function PrDraftEditor({ run, edit, save, notice }: { run: SampleRun; edit: (field: keyof Draft,value: string) => void; save: () => void; notice: string }) {
  const [copied,setCopied] = useState(false)
  const [copyError,setCopyError] = useState('')
  const copy = async () => {
    try { await navigator.clipboard.writeText(draftMarkdown(run)); setCopied(true); setCopyError('') }
    catch { setCopyError('Clipboard unavailable. Select and copy the Markdown below.'); setCopied(false) }
  }
  return <section className="draft-panel"><div className="panel-header"><span><FileText size={16}/>YOUR PR HANDOFF</span><span className="badge badge-neutral">Editable sample</span></div><div className="draft-heading"><h2>Ready for your words.</h2><p>Review, refine, and copy. Nothing is published automatically.</p></div><div className="draft-blocks">{blocks.map(({key,title,source},i) => <div className="draft-block" key={key}><div className="draft-label"><label htmlFor={`draft-${key}`}><span>0{i+1}</span>{title}</label><small>{source}</small></div><textarea id={`draft-${key}`} value={run.draft[key]} maxLength={20000} rows={key === 'tested' ? 6 : 3} onChange={event => { edit(key,event.target.value); setCopied(false) }}/></div>)}</div><div className="draft-actions"><button className="button button-secondary" onClick={save}><Save size={15}/>Save sample</button><button className="button button-primary" onClick={() => void copy()}>{copied ? <Check size={15}/> : <Copy size={15}/>} {copied ? 'Copied with sample label' : 'Copy PR draft'}</button></div><p className="draft-notice" aria-live="polite">{copyError || (copied ? 'Copied as Markdown. The sample-data disclosure is included.' : notice || 'Edits stay in this session until you save the sample.')}</p>{copyError && <textarea aria-label="Copy Markdown manually" readOnly rows={12} value={draftMarkdown(run)} className="manual-copy"/>}</section>
}
