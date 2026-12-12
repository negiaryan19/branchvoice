import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import { AudioLines, Check, ChevronDown, Command, GitBranch, LockKeyhole, Mic, RotateCcw, ShieldCheck, Square, X } from 'lucide-react'
import type { StudioController } from '../hooks/useSampleStudio'
import { useVoiceAudio } from '../hooks/useVoiceAudio'
import { Globe } from '../components/product/Globe'
import { SpotlightCard } from '../components/motion/SpotlightCard'
import { BorderBeam } from '../components/motion/BorderBeam'
import { PrDraftEditor } from '../components/product/PrDraftEditor'
import { TestReceipt } from '../components/product/TestReceipt'
import { stateAppearance, type AgentState } from '../agentState'
import { COMMIT_A, COMMAND, SAMPLE_CHANGES } from '../lib/demo'

const stateChoices: AgentState[] = ['IDLE','LISTENING','PLANNING','READ_EXECUTION','AWAITING_APPROVAL','EXECUTING_WRITE','RECONCILING','VERIFIED','FAILED','CANCELLED']
const statusTitles = { idle: 'Start with the story.', approval: 'A moment for your approval.', running: 'Putting the sample together.', complete: 'A clearer handoff.', cancelled: 'Your call. Cancelled.' }
export function WorkspacePage({ studio }: { studio: StudioController }) {
  const { session, dispatch } = studio
  const addTranscript = useCallback((text: string) => {
    const existing = session.why.trim()
    dispatch({type:'edit',field:'why',value:existing ? `${existing}\n${text}` : text})
  }, [dispatch, session.why])
  const audio = useVoiceAudio(addTranscript)
  const [visualState,setVisualState] = useState<AgentState | null>(null)
  const [lab,setLab] = useState(false)
  const approval = useRef<HTMLButtonElement>(null)
  const completeHeading = useRef<HTMLHeadingElement>(null)
  const realState: AgentState = session.phase === 'approval' ? 'AWAITING_APPROVAL' : session.phase === 'running' ? 'EXECUTING_WRITE' : session.phase === 'complete' ? session.run?.scenario === 'failing' ? 'FAILED' : 'VERIFIED' : session.phase === 'cancelled' ? 'CANCELLED' : 'IDLE'
  const state = audio.listening ? 'LISTENING' : audio.transcribing ? 'PLANNING' : visualState ?? realState
  const appearance = stateAppearance[state]
  useEffect(() => {
    if (session.phase === 'approval') approval.current?.focus()
    if (session.phase === 'complete') completeHeading.current?.focus()
    if (session.phase !== 'idle') audio.cancel()
  }, [session.phase,audio.cancel])
  useEffect(() => {
    const keyboard = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        audio.cancel()
        if (session.phase === 'approval') { dispatch({type:'cancel'}); event.preventDefault() }
      }
      if (event.altKey && event.code === 'Space' && !event.metaKey && !event.ctrlKey && session.phase === 'idle' && !event.repeat) {
        event.preventDefault()
        if (audio.listening) audio.finish()
        else if (!audio.pending && !audio.transcribing) void audio.start()
      }
      if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && session.phase === 'idle') {
        event.preventDefault(); dispatch({type:'review'})
      }
    }
    addEventListener('keydown',keyboard)
    return () => removeEventListener('keydown',keyboard)
  }, [audio.cancel,audio.finish,audio.listening,audio.pending,audio.start,audio.transcribing,dispatch,session.phase])
  const reset = () => { audio.cancel(); setVisualState(null); dispatch({type:'reset'}) }
  return <div className="workspace-page" style={{'--state-color':appearance.color,'--state-secondary':appearance.secondary} as CSSProperties}>
    <section className="workspace-heading"><div><p className="eyebrow">YOUR WORKSPACE</p><h1 ref={completeHeading} tabIndex={-1}>{statusTitles[session.phase]}</h1><p>{session.phase === 'complete' ? 'Your intent and the evidence, ready for a human review.' : 'The why, the edge case, and the proof—in one place.'}</p></div><span className="badge badge-neutral"><span className="status-dot"/>Sample workflow</span></section>
    <div className="repo-context"><div><span className="context-example">EXAMPLE REPOSITORY</span><strong>FlowCast</strong><span className="context-separator">/</span><code><GitBranch size={14}/>fix/redis-lock</code><code className="commit-chip">{session.head.slice(0,7)}</code></div><span>No editor connected</span></div>
    <div className="workspace-disclosure"><ShieldCheck size={14}/><span>This is an interactive sample. No repository is read and no command is executed.</span></div>
    <div className={`workbench ${session.phase === 'complete' ? 'workbench-complete' : ''}`}>
      <div className="intent-column">
        <section className="voice-panel"><div className="panel-header"><span><AudioLines size={15}/>VOICE & INTENT</span><span>{audio.listening ? 'RECORDING' : audio.transcribing ? 'GROQ WHISPER' : visualState ? 'STATE PREVIEW' : 'EN + हि'}</span></div><div className="workspace-globe"><Globe state={state} sample={audio.sample}/></div><div className="voice-status" aria-live="polite"><span className="status-dot"/>{audio.transcribing ? 'Turning speech into text' : !visualState && session.phase === 'running' ? 'Simulating the sample handoff' : appearance.label}</div><p className="voice-caption">{audio.listening ? 'Speak naturally, then stop to transcribe.' : audio.transcribing ? 'Your recording is being transcribed.' : visualState ? 'Visual preview only. Workflow state is unchanged.' : 'Speak the why. Keep the context.'}</p></section>
        {session.phase !== 'complete' && <SpotlightCard className="intent-card"><div className="intent-card-heading"><h2>Your intent</h2>{session.phase === 'idle' && <button className="text-button" onClick={() => dispatch({type:'load-example'})}>Use example</button>}</div><label htmlFor="intent-why">Why did you make this change?</label><textarea id="intent-why" placeholder="Do requests ek saath aa rahi thi, isliye Redis lock add kiya…" value={session.why} onChange={event => dispatch({type:'edit',field:'why',value:event.target.value})} rows={4} maxLength={16000} readOnly={session.phase !== 'idle'}/><label htmlFor="intent-concern">Where should the reviewer look closer?<span>Optional</span></label><textarea id="intent-concern" placeholder="Token refresh when the lock expires mid-request…" value={session.closerLook} onChange={event => dispatch({type:'edit',field:'closerLook',value:event.target.value})} rows={2} maxLength={4000} readOnly={session.phase !== 'idle'}/><div className="intent-tools"><span>English or Hinglish · <kbd>⌥ Space</kbd></span><button className={`button button-secondary button-small ${audio.listening ? 'recording' : ''}`} disabled={audio.pending || audio.transcribing || session.phase !== 'idle'} onClick={() => audio.listening ? audio.finish() : void audio.start()}>{audio.listening ? <Square size={13}/> : <Mic size={14}/>} {audio.pending ? 'Requesting…' : audio.transcribing ? 'Transcribing…' : audio.listening ? 'Stop & transcribe' : 'Start microphone'}</button></div><p className="mic-disclosure">Press <kbd>⌥ Space</kbd> anywhere in BranchVoice. Recordings are sent through the backend to Groq for transcription and are not stored by BranchVoice.</p>{audio.error && <p className="inline-error" role="alert">{audio.error}</p>}</SpotlightCard>}
        <section className="workflow-progress" aria-label="Handoff progress"><h2>THE HANDOFF</h2>{[
          {title:'Your intent',detail:'Root cause and review focus',done:session.phase !== 'idle'},
          {title:'Your approval',detail:'Exact command and pinned commit',done:['running','complete'].includes(session.phase)},
          {title:'The receipt',detail:'Illustrative pass or failure result',done:session.phase === 'complete'},
          {title:'Your PR draft',detail:'Four blocks. Fully editable.',done:session.phase === 'complete'},
        ].map((step,i) => <div className={`progress-step ${step.done ? 'done' : ''}`} key={step.title}><span>{step.done ? <Check size={12}/> : i+1}</span><div><h3>{step.title}</h3><p>{step.detail}</p></div></div>)}</section>
      </div>
      <div className="result-column">
        {session.phase === 'idle' && <><section className="sample-setup"><p className="eyebrow">FROM YOUR INTENT TO A PR</p><h2>A little context.<br/><span>A lot less guesswork.</span></h2><p>Try the handoff with a sample Redis-lock change. Add your explanation, choose a result, then inspect the approval.</p><fieldset className="scenario-picker"><legend>Sample result</legend><label><input type="radio" name="scenario" value="failing" checked={session.scenario === 'failing'} onChange={() => dispatch({type:'scenario',value:'failing'})}/><span>One failing test<small>See an honest failure receipt</small></span></label><label><input type="radio" name="scenario" value="passing" checked={session.scenario === 'passing'} onChange={() => dispatch({type:'scenario',value:'passing'})}/><span>All tests pass<small>See the successful handoff</small></span></label></fieldset><button className="button button-primary review-button" disabled={!session.why.trim()} onClick={() => dispatch({type:'review'})}>Review sample run <kbd>⌘ ↵</kbd></button>{!session.why.trim() && <p className="form-hint">Add your intent or choose “Use example” to continue.</p>}</section><section className="sample-diff"><div className="panel-header"><span><GitBranch size={14}/>THE SAMPLE CHANGE</span><span>2 files</span></div>{SAMPLE_CHANGES.map(file => <div className="diff-file" key={file.path}><code>{file.path}</code><span><b>+{file.added}</b> <i>−{file.removed}</i></span></div>)}<p>Illustrative diff map. Not read from your checkout.</p></section></>}
        {session.phase === 'approval' && <SpotlightCard className="approval-card"><BorderBeam/><div className="approval-icon"><LockKeyhole size={24}/></div><span className="badge badge-amber">Approval required · sample</span><h2>You’re in control.</h2><p>Inspect the command and exact commit before continuing the simulation.</p><div className="approval-command"><span>COMMAND</span><code>{COMMAND}</code></div><dl className="approval-facts"><div><dt>Repository</dt><dd>FlowCast</dd></div><div><dt>Pinned commit</dt><dd><code title={COMMIT_A}>{COMMIT_A.slice(0,7)}</code></dd></div><div><dt>Sample scenario</dt><dd>{session.scenario === 'failing' ? '14 passed / 1 failed' : '15 passed / 0 failed'}</dd></div><div><dt>Execution</dt><dd>Simulation only</dd></div></dl><p className="approval-disclosure">This approval changes only the local demo. It does not authorize a real command or external write.</p><div className="approval-buttons"><button className="button button-secondary" onClick={() => dispatch({type:'cancel'})}>Reject <kbd>esc</kbd></button><button ref={approval} className="button button-amber" onClick={() => dispatch({type:'approve'})}>Approve sample <kbd>↵</kbd></button></div></SpotlightCard>}
        {session.phase === 'running' && <section className="running-panel" role="status"><span className="running-indicator"/><p className="eyebrow">SIMULATING THE HANDOFF</p><h2>Keeping the story<br/>with the change.</h2><p>Preparing a labeled sample receipt and draft.</p><code>{COMMIT_A.slice(0,7)} · {COMMAND}</code></section>}
        {session.phase === 'cancelled' && <section className="cancelled-panel"><X size={30}/><span className="badge badge-neutral">Cancelled</span><h2>Nothing happened.<br/>Exactly as requested.</h2><p>No sample receipt was generated. No command was executed.</p><button className="button button-secondary" onClick={reset}><RotateCcw size={14}/>Start again</button></section>}
        {session.phase === 'complete' && session.run && <><div className="completed-toolbar"><span className="badge badge-neutral">Sample handoff complete</span><button className="text-button" onClick={reset}><RotateCcw size={13}/>New sample</button></div>{session.run.head !== session.run.commit && <div className="moved-warning"><GitBranch size={18}/><div><strong>HEAD moved. This receipt didn’t.</strong><p>Sample commit {session.run.commit.slice(0,7)} was approved. HEAD is now {session.run.head.slice(0,7)}. A new run is required.</p></div></div>}<TestReceipt run={session.run}/><PrDraftEditor run={session.run} edit={(field,value) => dispatch({type:'edit-draft',field,value})} save={() => studio.save(session.run!)} notice={studio.storageNotice}/></>}
      </div>
    </div>
    {import.meta.env.DEV && <details className="state-lab" open={lab} onToggle={event => setLab(event.currentTarget.open)}><summary><Command size={14}/>State lab <span>Development only</span><ChevronDown size={13}/></summary><div>{stateChoices.map(value => <button key={value} aria-pressed={visualState === value} onClick={() => { audio.cancel(); setVisualState(value) }}>{value.replaceAll('_',' ').toLowerCase()}</button>)}<button onClick={() => { audio.cancel(); setVisualState(null) }}>Follow workflow</button><button onClick={() => dispatch({type:'move-head'})}>Push sample commit B</button></div></details>}
  </div>
}
