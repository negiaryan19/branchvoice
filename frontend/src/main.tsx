import { useEffect, useRef, useState, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { api, type Draft, type Repo, type Run, type RunListItem } from './api'
import './style.css'

const states: Record<string, string> = { M: 'Modified', A: 'Added', D: 'Deleted', '?': 'Untracked', T: 'Type changed', U: 'Unmerged' }
const time = (iso: string | null) => iso ? new Date(iso).toLocaleString() : '—'
const comparison = (r: Repo) => ({path: r.repo, base: r.base, include_working: r.include_working})
function requestHint(text: string) {
  const run = /\b(run|tests?|check|checks|chalao)\b/i.test(text)
  const draft = /\b(draft|diff|description|summary)\b/i.test(text)
  const literal = /\b(likho|write|type|paste|dictate|dictation)\b/i.test(text)
  if (run && !draft && !literal) return 'Check request detected. Review the saved command below, or keep your words as dictation.'
  if (draft && !run && !literal) return 'Draft request detected. Choose Draft from diff, or keep your words as dictation.'
  return 'Keep these words as dictation or select an action below.'
}
function outcome(r: RunListItem) {
  return r.status === 'completed' ? (r.exit_code === 0 ? 'Succeeded' : 'Failed') : r.status.replaceAll('_', ' ')
}

function Modal({title, children, close}: {title: string; children: ReactNode; close: () => void}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return <dialog ref={ref} aria-labelledby="dialog-title" onCancel={e => { e.preventDefault(); close() }}>
    <div className="dialog-head"><h2 id="dialog-title">{title}</h2><button aria-label="Close dialog" onClick={close}>×</button></div>
    <div className="dialog-body">{children}</div>
  </dialog>
}

function App() {
  const [demo, setDemo] = useState<{demo_path: string; demo_ready: boolean} | null>(null)
  const [path, setPath] = useState('')
  const [repo, setRepo] = useState<Repo | null>(null)
  const [base, setBase] = useState('')
  const [includeWorking, setIncludeWorking] = useState(true)
  const [executable, setExecutable] = useState('')
  const [args, setArgs] = useState('[]')
  const [request, setRequest] = useState('')
  const [kept, setKept] = useState(false)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [ticket, setTicket] = useState<Run | null>(null)
  const [output, setOutput] = useState<Run | null>(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [copied, setCopied] = useState(false)
  useEffect(() => { api<typeof demo>('info').then(setDemo).catch(() => setError('Local service unavailable. Start the FastAPI backend, then refresh.')) }, [])

  async function task(label: string, fn: () => Promise<void>) {
    setBusy(label); setError(''); setNotice('')
    try { await fn() } catch (err) { setError(err instanceof Error ? err.message : String(err)) }
    finally { setBusy('') }
  }
  function putRepo(r: Repo) {
    setRepo(r); setPath(r.repo); setBase(r.base); setIncludeWorking(r.include_working)
    setExecutable(r.argv?.[0] ?? ''); setArgs(JSON.stringify(r.argv?.slice(1) ?? []))
  }
  async function inspect(target: string, chosenBase?: string, working = true) {
    const r = await api<Repo>('repository', {path: target, base: chosenBase || null, include_working: working})
    putRepo(r); setDraft(null); setCopied(false); setKept(false)
  }
  function clearSelection(value: string) {
    setPath(value); setRepo(null); setDraft(null); setError(''); setNotice(''); setKept(false)
  }
  let parsed: unknown
  try { parsed = JSON.parse(args) } catch { parsed = null }
  const validArgs = Array.isArray(parsed) && parsed.every(x => typeof x === 'string')
  const checkSaved = repo?.argv && validArgs && JSON.stringify([executable, ...(parsed as string[])]) === JSON.stringify(repo.argv)
  const scopeReady = !!repo && base === repo.base
  const canRun = scopeReady && checkSaved && repo?.runner.available
  async function saveCheck() {
    if (!repo || !validArgs) return
    await api('settings', {path: repo.repo, executable, args: parsed})
    putRepo(await api<Repo>('repository', comparison(repo)))
    setNotice('Check saved for ' + repo.name + '.')
  }
  async function generate(runId: string | null) {
    if (!repo) return
    const fresh = await api<Repo>('repository', comparison(repo))
    putRepo(fresh)
    setDraft(null); setCopied(false)
    setDraft(await api<Draft>('drafts', {...comparison(fresh), run_id: runId}))
  }
  async function approve() {
    if (!ticket || !repo) return
    const id = ticket.id
    try {
      const run = await api<Run>('checks/' + id + '/approve', {})
      if (run.dirty && !repo.include_working) {
        putRepo(await api<Repo>('repository', comparison(repo)))
        setOutput(run)
        setNotice('Run recorded against the dirty tree. Include uncommitted changes to attach it.')
      } else {
        setNotice('Check recorded · ' + outcome(run))
        await generate(run.id)
      }
    } finally { setTicket(null) }
  }
  function cancel() {
    if (!ticket || busy) return
    const id = ticket.id
    void task('Cancelling', async () => { await api('checks/' + id + '/cancel', {}); setTicket(null) })
  }
  const showOutput = (id: string) => task('Loading output', async () => setOutput(await api<Run>('checks/' + id)))
  const isBusy = Boolean(busy)
  return <>
    <header className="top"><div className="top-inner">
      <div className="brand"><span className="brand-glyph" aria-hidden="true"><i/><i/><i/><i/></span>BranchVoice</div>
      <a className="top-tag" href="/tasks"><i className="dot"/>Task desk</a>
    </div></header>
    <main>
      <div className="page-head"><h1>PR workspace</h1></div>
      <section className="card picker" aria-label="Repository selection">
        <form onSubmit={e => {e.preventDefault(); void task('Opening repository', () => inspect(path))}}>
          <label htmlFor="repo-path">Local repository</label>
          <div className="picker-row"><input id="repo-path" className="mono" placeholder="/Users/you/projects/FlowCast" value={path}
            onChange={e => clearSelection(e.target.value)} disabled={isBusy} spellCheck={false}/>
            <button className="primary" disabled={!path.trim() || isBusy}>Open repository</button>
            <button type="button" disabled={!demo?.demo_ready || isBusy} onClick={() => void task('Opening demo', () => inspect(demo!.demo_path))}>Open demo</button>
          </div>
        </form>
        {demo && !demo.demo_ready && <small>Set up the fixture with <code>python -m fixtures.create_demo</code>, then refresh.</small>}
      </section>
      <div aria-live="polite" className="messages">{busy && <div className="message">{busy}…</div>}{error && <div role="alert" className="message error">{error}</div>}{notice && !busy && <div className="message">{notice}</div>}</div>
      <div className="workspace">
        <div className="column">
          <section className="card"><div className="card-head"><h2>{repo ? repo.name : 'Repository changes'}</h2>
            {repo && <span className={'badge ' + (repo.dirty ? 'amber' : '')}>{repo.dirty ? 'Dirty tree' : 'Clean tree'}</span>}</div>
            {repo ? <div className="card-body">
              <div className="branch-line"><span className="branch-icon" aria-hidden="true">⑂</span><strong className="mono">{repo.branch}</strong><code>{repo.commit.slice(0, 8)}</code></div>
              <form className="base-row" onSubmit={e => {e.preventDefault();void task('Refreshing comparison', () => inspect(repo.repo, base, repo.include_working))}}>
                <label htmlFor="base">Comparison base</label><div className="inline"><input id="base" className="mono" value={base} disabled={isBusy}
                onChange={e => {setBase(e.target.value); setDraft(null)}} spellCheck={false}/><button disabled={isBusy}>Apply</button></div>
              </form>
              <label className="toggle"><input type="checkbox" checked={includeWorking} disabled={isBusy}
                onChange={e => {
                  const next = e.currentTarget.checked
                  setIncludeWorking(next)
                  void task('Refreshing comparison', async () => {
                    try { await inspect(repo.repo, repo.base, next) }
                    catch (err) { setIncludeWorking(repo.include_working); throw err }
                  })
                }}/>Include uncommitted changes</label>
              <div className="sub-head"><h3>Changed files</h3><span className="count">{repo.files.length}</span></div>
              {repo.files.length ? <ul className="files">{repo.files.map(f => <li key={f.path}>
                <span title={states[f.status]} aria-label={states[f.status]} className={'file-status s' + (f.status === '?' ? 'new' : f.status)}>{f.status}</span>
                <span className="mono file-path">{f.path}</span>{f.added !== null && <span className="delta">+{f.added} <em>−{f.removed}</em></span>}
              </li>)}</ul> : <p className="quiet">No changed files in this comparison.</p>}
            </div> : <p className="card-body empty">Open a working tree or try the demo to inspect its branch and changed files.</p>}
          </section>
          {repo && <>
            <section className="card"><div className="card-head"><h2>Configured check</h2></div><div className="card-body">
              {repo.demo_argv && <label>Demo scenario<select aria-label="Demo scenario" disabled={isBusy}
                value={validArgs && JSON.stringify([executable, ...(parsed as string[]).slice(0, -1)]) === JSON.stringify(repo.demo_argv.slice(0,-1)) ? (parsed as string[]).at(-1) : ''}
                onChange={e => {setExecutable(repo.demo_argv![0]);setArgs(JSON.stringify([...repo.demo_argv!.slice(1,-1),e.target.value]));setNotice('')}}>
                <option value="" disabled>Custom</option><option value="pass">Passing check</option><option value="fail">Failing check</option><option value="skip">Check with a skipped test</option>
              </select></label>}
              <label>Executable<input className="mono" placeholder="python" value={executable} onChange={e => setExecutable(e.target.value)} disabled={isBusy}/></label>
              <label>Arguments <span className="hint">JSON array</span><textarea className="mono args" spellCheck={false} value={args} disabled={isBusy} onChange={e => setArgs(e.target.value)}/></label>
              {!validArgs && <small className="bad">Enter a JSON list of strings, one per argument.</small>}
              <div className="actions"><button onClick={() => void task('Saving configuration',saveCheck)} disabled={!validArgs || !executable.trim() || isBusy}>Save check</button>
                <small>{checkSaved ? 'Saved configuration' : 'Unsaved configuration'}</small></div>
              <div className={'runner '+ (!repo.runner.available ? 'warn' : '')}><b>{repo.runner.label}</b>{repo.runner.reason && <p>{repo.runner.reason}</p>}</div>
            </div></section>
          </>}
        </div>
        <div className="column">
          <section className="card"><div className="card-head"><h2>Typed request</h2></div>
            <div className="card-body"><label className="visually-hidden" htmlFor="request">Request</label>
              <textarea id="request" className="request" placeholder="FlowCast ka diff dekho aur PR draft banao…" value={request} disabled={isBusy}
                onChange={e => {setRequest(e.target.value);setKept(false)}}/>
              {request.trim() && <div className="intent">
                {kept ? <><b>Dictation preview</b><p className="verbatim">{request}</p></> :
                  <><span>{requestHint(request)}</span><button disabled={isBusy} onClick={() => setKept(true)}>Keep as dictation</button></>}
              </div>}
              <div className="actions"><button className="primary" disabled={!scopeReady || isBusy} onClick={() => void task('Drafting from diff', () => generate(null))}>Draft from diff</button>
                <button disabled={!canRun || isBusy} onClick={() => void task('Preparing approval', async () => setTicket(await api<Run>('checks/preview',{path:repo!.repo})))}>Run configured check</button></div>
              {repo && !scopeReady && <small>Apply the comparison base to continue.</small>}
              {repo && !repo.include_working && repo.dirty && <small>Checks use the working tree. A dirty run can only be attached to a working-tree draft.</small>}
            </div></section>
          <section className="card draft"><div className="card-head"><h2>PR draft</h2><span className="badge">Markdown</span></div>
            {draft ? <><pre className="markdown" aria-label="PR draft text">{draft.markdown}</pre><div className="draft-actions">
              <button className="primary" disabled={isBusy} onClick={() => void task('Copying draft', async () => {await navigator.clipboard.writeText(draft.markdown);setCopied(true)})}>{copied ? 'Copied' : 'Copy PR draft'}</button>
              {draft.run_id && <button disabled={isBusy} onClick={() => void showOutput(draft.run_id!)}>Open attached output</button>}</div></>
              : <div className="draft-empty"><span className="document" aria-hidden="true"><i/><i/><i/></span><h3>Your draft appears here</h3><p>Draft from the selected diff or attach evidence from an approved check.</p></div>}
          </section>
          {repo && <section className="card"><div className="card-head"><h2>Recent check runs</h2></div>
            {repo.history.length ? <ul className="runs">{repo.history.map(run => <li key={run.id}><div><b>{outcome(run)}</b><small>{time(run.started_at)} · {run.commit_id.slice(0,8)} · {run.dirty ? 'dirty' : 'clean'}</small></div>
              <button disabled={isBusy} onClick={() => void showOutput(run.id)}>Output</button>
              <button disabled={isBusy || !scopeReady || !['completed','timed_out','error','runner_error'].includes(run.status)} onClick={() => void task('Attaching evidence', () => generate(run.id))}>Use in draft</button>
            </li>)}</ul> : <p className="empty card-body">No checks run for this repository yet.</p>}
          </section>}
        </div>
      </div>
    </main>
    {ticket && <Modal title="Approve check run" close={cancel}>
      <p>This command will run on a snapshot of the selected repository.</p>
      <label>Exact command<pre>{ticket.command}</pre></label>
      <dl><dt>Working directory</dt><dd>{ticket.cwd}</dd><dt>Source repository</dt><dd>{ticket.repo}</dd>
        <dt>Revision</dt><dd>{ticket.branch} · {ticket.commit_id.slice(0,12)} · {ticket.dirty ? 'dirty' : 'clean'}</dd>
        <dt>Runner</dt><dd>{ticket.runner === 'fixture' ? 'Built-in fixture only' : 'Isolated local Docker'}{ticket.image && ' · ' + ticket.image}</dd></dl>
      <div className="actions"><button className="primary" disabled={isBusy} onClick={() => void task('Running configured check', approve)}>{isBusy ? 'Working…' : 'Approve and run'}</button><button disabled={isBusy} onClick={cancel}>Cancel</button></div>
    </Modal>}
    {output && <Modal title="Check output" close={() => setOutput(null)}><div className="result-heading"><b>{outcome(output)}</b><code>exit {output.exit_code ?? '—'}</code></div>
      <dl><dt>Run ID</dt><dd>{output.id}</dd><dt>Repository</dt><dd>{output.repo}</dd><dt>Revision</dt><dd>{output.branch} · {output.commit_id} · {output.dirty ? 'dirty' : 'clean'}</dd>
      <dt>Command</dt><dd>{output.command}</dd><dt>Working directory</dt><dd>{output.cwd}</dd><dt>Started / finished</dt><dd>{time(output.started_at)} / {time(output.finished_at)}</dd></dl>
      {output.detail && <p>{output.detail}</p>}
      <h3>stdout <a className="raw-link" href={'/api/checks/'+output.id+'/logs/stdout'} download>Save raw</a></h3><pre aria-label="stdout">{output.stdout || '(empty)'}</pre><h3>stderr <a className="raw-link" href={'/api/checks/'+output.id+'/logs/stderr'} download>Save raw</a></h3><pre aria-label="stderr">{output.stderr || '(empty)'}</pre>
    </Modal>}
  </>
}
createRoot(document.getElementById('root')!).render(<App/>)
