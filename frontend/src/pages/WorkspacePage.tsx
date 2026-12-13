import { useCallback, useEffect, useMemo, useState, type CSSProperties } from 'react'
import { CheckCircle2, Clipboard, GitBranch, LockKeyhole, Mic, RotateCcw, ShieldCheck, Square, Terminal, XCircle } from 'lucide-react'
import { useCloudJob } from '../hooks/useCloudJob'
import { useVoiceAudio } from '../hooks/useVoiceAudio'
import { evidenceDraft } from '../lib/cloudEvidence'
import { stateAppearance, type AgentState } from '../agentState'

const SHA = /^[0-9a-f]{40}$|^[0-9a-f]{64}$/
const stateMap:Record<string,AgentState> = {
  IDLE:'IDLE',QUEUED:'QUEUED',PLANNING:'PLANNING',AWAITING_APPROVAL:'AWAITING_APPROVAL',
  APPROVED:'APPROVED',EXECUTING:'EXECUTING_WRITE',VERIFIED:'VERIFIED',FAILED:'FAILED',CANCELLED:'CANCELLED',
}

export function WorkspacePage() {
  const cloud = useCloudJob()
  const [repo,setRepo] = useState('')
  const [branch,setBranch] = useState('')
  const [sha,setSha] = useState('')
  const [intent,setIntent] = useState('')
  const [draft,setDraft] = useState(() => evidenceDraft('',null))
  const [copyNotice,setCopyNotice] = useState('')
  const addTranscript = useCallback((text:string) => setIntent(value => value.trim() ? `${value.trim()}\n${text}` : text),[])
  const audio = useVoiceAudio(addTranscript)
  const visualState = audio.listening ? 'LISTENING' : audio.transcribing ? 'PLANNING' : stateMap[cloud.state] || 'IDLE'
  const appearance = stateAppearance[visualState]
  const pinnedSha = cloud.approval?.commit_sha || cloud.receipt?.commit_sha
  const stale = cloud.receipt?.status === 'STALE' || Boolean(pinnedSha && sha && pinnedSha !== sha)
  const canSubmit = Boolean(intent.trim() && repo.trim() && branch.trim() && SHA.test(sha)) && !cloud.job
  const policy = 'ASK'
  const statusLabel = appearance.label

  useEffect(() => { setDraft(evidenceDraft(intent,cloud.receipt)) },[intent,cloud.receipt])
  useEffect(() => {
    const keyboard = (event:KeyboardEvent) => {
      if (event.altKey && event.code === 'Space' && !event.repeat && !event.metaKey && !event.ctrlKey) {
        event.preventDefault()
        if (audio.listening) audio.finish()
        else if (!audio.pending && !audio.transcribing && !cloud.job) void audio.start()
      }
    }
    addEventListener('keydown',keyboard); return () => removeEventListener('keydown',keyboard)
  },[audio.finish,audio.listening,audio.pending,audio.start,audio.transcribing,cloud.job])

  const submit = () => void cloud.submit({input_text:intent.trim(),repo:repo.trim(),branch:branch.trim(),commit_sha:sha})
  const copyDraft = async () => {
    try { await navigator.clipboard.writeText(draft); setCopyNotice('Copied') }
    catch { setCopyNotice('Copy unavailable — select the draft manually') }
  }
  const facts = cloud.approval
  const receipt = cloud.receipt
  const logText = cloud.logs.length ? cloud.logs.join('\n') : 'Waiting for durable job events…'
  const shortSha = (pinnedSha || sha).slice(0,7)
  const receiptFinal = receipt && ['COMPLETED','FAILED','STALE'].includes(receipt.status)

  return <div className="live-workspace" style={{'--state-color':appearance.color,'--state-secondary':appearance.secondary} as CSSProperties}>
    <section className="workspace-heading live-heading"><div><p className="eyebrow">TRUSTED LOCAL WORKSPACE</p><h1>Speak. Inspect. Approve. Verify.</h1><p>Every write stays pinned to an exact command, target and commit.</p></div><span className={`badge ${cloud.connection === 'live' ? 'badge-green' : 'badge-neutral'}`}><span className="status-dot"/>{cloud.connection === 'live' ? 'SSE live' : cloud.connection === 'reconnecting' ? 'SSE reconnecting' : 'Not connected'}</span></section>

    <div className="live-topbar">
      <label>Repository<input value={repo} onChange={event=>setRepo(event.target.value)} placeholder="/absolute/path/to/repo" disabled={Boolean(cloud.job)}/></label>
      <label>Branch<input value={branch} onChange={event=>setBranch(event.target.value)} placeholder="main" disabled={Boolean(cloud.job)}/></label>
      <label className="sha-input">Commit SHA<input value={sha} onChange={event=>setSha(event.target.value.trim().toLowerCase())} placeholder="40 or 64 lowercase hex" disabled={Boolean(cloud.job)}/></label>
      <span className="badge badge-neutral"><span className="status-dot"/>{statusLabel}</span>
    </div>

    {stale && <div className="moved-warning"><GitBranch size={18}/><div><strong>Commit changed after approval.</strong><p>Approved {pinnedSha?.slice(0,12)}; the form now shows {sha.slice(0,12)}. Reset and submit a fresh job.</p></div></div>}
    <div className="workspace-disclosure"><ShieldCheck size={14}/><span>Cloud API evidence is real. A diff appears only when a trusted native repository bridge can inspect the selected path.</span></div>

    <div className="live-command-row">
      <textarea aria-label="Command intent" value={intent} onChange={event=>setIntent(event.target.value)} placeholder="Backend tests chalao aur verified PR draft banao…" disabled={Boolean(cloud.job)} rows={2}/>
      <button className={`button button-secondary ${audio.listening?'recording':''}`} disabled={Boolean(cloud.job)||audio.pending||audio.transcribing} onClick={()=>audio.listening?audio.finish():void audio.start()}>{audio.listening?<Square size={14}/>:<Mic size={16}/>} {audio.transcribing?'Transcribing…':audio.listening?'Stop':'Mic'}</button>
      <button className="button button-primary" disabled={!canSubmit} onClick={submit}>Submit job</button>
    </div>
    <div className="live-command-meta"><span>English or Hinglish · <kbd>⌥ Space</kbd></span>{audio.error&&<span className="inline-error" role="alert">{audio.error}</span>}{cloud.error&&<span className="inline-error" role="alert">{cloud.error}</span>}</div>

    <div className="live-grid">
      <div className="live-left">
        <section className="live-panel"><div className="panel-header"><span><GitBranch size={14}/>DIFF / DRY-RUN PREVIEW</span><span>{facts?'PINNED':'DRAFT'}</span></div>
          <dl className="live-facts"><div><dt>Repository</dt><dd>{facts?.repo||repo||'Not selected'}</dd></div><div><dt>Branch</dt><dd>{facts?.branch||branch||'Not selected'}</dd></div><div><dt>Commit</dt><dd><code>{shortSha||'Not selected'}</code></dd></div><div><dt>Diff</dt><dd>Native bridge not connected</dd></div></dl>
        </section>

        <section className={`live-panel sentinel-card policy-${policy.toLowerCase()}`}><div className="panel-header"><span><LockKeyhole size={14}/>SENTINEL POLICY</span><span className="badge badge-amber">{policy}</span></div>
          <h2>{facts?'Exact approval snapshot':'Write action requires approval'}</h2>
          <p>{facts?'Inspect the immutable evidence below.':'Submit the intent to create a commit-pinned approval snapshot.'}</p>
          <div className="approval-command"><span>EXACT COMMAND</span><code>{facts?.command||'pytest tests/backend -q'}</code></div>
          <div className="trust-badges"><span>--network=none</span><span>read-only</span><span>90s</span><span>{shortSha||'SHA required'}</span></div>
          {facts?.decision==='PENDING'&&<div className="approval-buttons"><button className="button button-secondary" onClick={()=>void cloud.decide('REJECTED')}>Reject</button><button className="button button-amber" disabled={stale} onClick={()=>void cloud.decide('APPROVED')}>Approve &amp; Run</button></div>}
          {facts&&facts.decision!=='PENDING'&&<p className="decision-note">Decision: <strong>{facts.decision}</strong>{facts.decided_at?` · ${new Date(facts.decided_at).toLocaleString()}`:''}</p>}
        </section>
        {cloud.job&&<button className="button button-quiet" onClick={()=>{audio.cancel();cloud.reset()}}><RotateCcw size={14}/>New job</button>}
      </div>

      <div className="live-right">
        <section className="live-terminal"><div className="panel-header"><span><Terminal size={14}/>DURABLE EVENT STREAM</span><span>Last-Event-ID {cloud.cursor}</span></div><pre>{logText}</pre></section>
        <section className={`live-panel receipt-card ${receiptFinal&&receipt?.exit_code!==0?'has-failure':''}`}><div className="panel-header"><span>{receiptFinal&&receipt?.status==='COMPLETED'?<CheckCircle2 size={14}/>:<XCircle size={14}/>}VERIFIED RECEIPT</span><span>{receipt?.status||'NOT RUN'}</span></div>
          {!receiptFinal?<div className="empty-receipt"><h2>Check not run</h2><p>{receipt?.status==='RUNNING'?'The approved sandbox is running.':receipt?.status==='PENDING'?'Approval is recorded; a trusted local worker has not claimed it.':'A receipt appears only after an approved check.'}</p></div>:<dl className="live-facts"><div><dt>Status</dt><dd>{receipt.status}</dd></div><div><dt>Exit code</dt><dd>{receipt.exit_code??'Unavailable'}</dd></div><div><dt>Commit proof</dt><dd><code>{receipt.commit_sha}</code></dd></div><div><dt>Runner</dt><dd>{receipt.runner||'Unavailable'}</dd></div>{receipt.detail&&<div><dt>Detail</dt><dd>{receipt.detail}</dd></div>}</dl>}
        </section>
        <section className="live-panel draft-panel-live"><div className="panel-header"><span>PR DRAFT</span><span>EDITABLE</span></div><textarea aria-label="PR draft" value={draft} onChange={event=>setDraft(event.target.value)} rows={12}/><div className="draft-actions"><span>{copyNotice}</span><button className="button button-secondary button-small" onClick={()=>void copyDraft()}><Clipboard size={14}/>Copy draft</button></div></section>
      </div>
    </div>
  </div>
}
