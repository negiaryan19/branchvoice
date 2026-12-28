import { useEffect, useRef, useState, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { ArrowLeft, ArrowRight, ArrowRightLeft, Check, CheckCircle2, ChevronRight, Clipboard,
  CodeXml, Download, FileCode2, FileDiff, FileText, FolderGit2, GitBranch, GitCommitHorizontal,
  GitPullRequest, History, Laptop, Moon, Play, RefreshCw, Search, ShieldCheck, Sun,
  Terminal, TriangleAlert, X, AudioLines, Settings2 } from 'lucide-react'
import { api, type Repo, type Run, type RunListItem, type Draft } from '../api'
import './desk.css'

const compare = (r:Repo) => ({path:r.repo,base:r.base,include_working:r.include_working})
const states:Record<string,string> = {M:'Modified',A:'Added',D:'Deleted','?':'Untracked',T:'Type changed',U:'Unmerged'}
const stamp=(iso:string|null)=>iso?new Date(iso).toLocaleString():'—'
const outcome=(r:RunListItem)=> r.status==='completed' ? (r.exit_code===0?'Passed':'Failed'):r.status.replaceAll('_',' ')
const short=(s:string)=>s.slice(0,8)
type Demo={demo_ready:boolean;demo_path:string}
type View='Changes'|'Checks'|'PR draft'
type Patch={patch:string;note:string}
const nameOf=(p:string)=>p.split('/').pop()
const same=(a:Repo,b:Repo)=>a.repo===b.repo&&a.commit===b.commit&&a.branch===b.branch&&a.merge_base===b.merge_base&&a.base===b.base&&a.include_working===b.include_working&&a.dirty===b.dirty&&JSON.stringify(a.files)===JSON.stringify(b.files)

function Modal({title,close,children}:{title:string;close:()=>void;children:ReactNode}){
  const ref=useRef<HTMLDialogElement>(null)
  useEffect(()=>{
    const el=ref.current!,prior=document.activeElement as HTMLElement
    el.showModal()
    el.querySelector<HTMLButtonElement>('[data-safe]')?.focus()
    return ()=>{el.close();prior?.focus()}
  },[])
  return <dialog ref={ref} aria-labelledby="dialog-title" onCancel={e=>{e.preventDefault();close()}}>
    <div className="bar"><h2 id="dialog-title">{title}</h2><button className="icon" aria-label="Close dialog" onClick={close}><X/></button></div>
    <div className="inside stack">{children}</div>
  </dialog>
}

function Graph(){
  return <svg className="graph" viewBox="0 0 280 128" fill="none" aria-hidden="true">
    <defs><pattern id="dots" height="13" width="13" patternUnits="userSpaceOnUse"><circle cx="5" cy="5" r="1" fill="currentColor" opacity=".2"/></pattern></defs>
    <rect width="280" height="128" fill="url(#dots)"/>
    <path d="M15 88H265" stroke="currentColor" strokeWidth="2" opacity=".45"/>
    <path d="M52 88C88 88 68 36 108 36H172C208 36 194 88 232 88" stroke="currentColor" strokeWidth="3"/>
    {[27,52,144,232,255].map(x=><circle key={x} cx={x} cy="88" r="5" fill="var(--paper)" stroke="currentColor" strokeWidth="2"/>)}
    {[108,146,174].map(x=><circle key={x} cx={x} cy="36" r="5" fill="var(--accent)" stroke="var(--paper)" strokeWidth="2"/>)}
    <circle cx="232" cy="88" r="15" fill="var(--accent)"/><path d="M225 88l5 5 9-10" stroke="white" strokeWidth="3" strokeLinecap="round"/>
  </svg>
}

function PatchView({repo,file}:{repo:Repo;file:string}){
  const [data,set]=useState<Patch|null>(null)
  const [error,fail]=useState('')
  useEffect(()=>{
    let current=true
    set(null);fail('')
    api<Patch>('pr/patch',{...compare(repo),file,commit:repo.commit,merge_base:repo.merge_base})
      .then(r=>{if(current)set(r)}).catch(e=>{if(current)fail(e.message)})
    return ()=>{current=false}
  },[repo,file])
  let left=0,right=0
  return <div className="preview">
    <div className="bar filetitle"><FileCode2/><code>{file}</code></div>
    {error&&<p role="alert" className="pad bad">{error}</p>}
    {!data&&!error&&<p className="pad">Reading changes…</p>}
    {data?.note&&<p className="pad">{data.note}</p>}
    {data?.patch&&<div className="diff" tabIndex={0} aria-label="File diff">{data.patch.replace(/\n$/,'').split('\n').map((line,i)=>{
      const hunk=/^@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(line)
      if(hunk){left=Number(hunk[1]);right=Number(hunk[2])}
      const inHunk=!!(left||right)&&!hunk
      const added=inHunk&&line.startsWith('+'),removed=inHunk&&line.startsWith('-'),plain=inHunk&&line.startsWith(' ')
      if(!inHunk&&!hunk&&/^(diff --git|index |--- |\+\+\+ )/.test(line))return null
      return <div key={i} className={added?'plus':removed?'minus':hunk?'hunk':''}><i>{plain||removed?left++:''}</i><i>{plain||added?right++:''}</i><span>{line}</span></div>
    })}</div>}
  </div>
}

function Markdown({value}:{value:string}){
  return <article className="render">{value.split('\n').map((line,i)=>{
    if(line.startsWith('## '))return <h3 key={i}>{line.slice(3)}</h3>
    if(!line)return null
    return <p key={i}>{line.replace(/^- /,'• ').split(/(`[^`]+`)/g).map((s,j)=>j%2?<code key={j}>{s.slice(1,-1)}</code>:s)}</p>
  })}</article>
}

function Desk(){
  const [dark,setDark]=useState(()=>localStorage.getItem('bv-pr-dark')==='1'||(!localStorage.getItem('bv-pr-dark')&&matchMedia('(prefers-color-scheme:dark)').matches))
  const [demo,setDemo]=useState<Demo|null>(null),[path,setPath]=useState('')
  const [repo,setRepo]=useState<Repo|null>(null),[base,setBase]=useState('')
  const [working,setWorking]=useState<boolean|null>(null)
  const [tab,setTab]=useState<View>('Changes'),[selected,select]=useState(''),[filter,setFilter]=useState('')
  const [exe,setExe]=useState(''),[args,setArgs]=useState('[]')
  const [ticket,setTicket]=useState<Run|null>(null),[output,setOutput]=useState<Run|null>(null)
  const [draft,setDraft]=useState<Draft|null>(null),[notes,setNotes]=useState(''),[edit,setEdit]=useState(false)
  const [busy,setBusy]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const [switching,switchRepo]=useState(false)
  const lock=useRef(false)
  useEffect(()=>{document.documentElement.dataset.theme=dark?'dark':'light';localStorage.setItem('bv-pr-dark',dark?'1':'0')},[dark])
  useEffect(()=>{api<Demo>('info').then(setDemo).catch(()=>setError('Backend unavailable. Start BranchVoice and refresh this page.'))},[])
  async function act(label:string,fn:()=>Promise<void>){
    if(lock.current)return
    lock.current=true;setBusy(label);setError('');setNotice('')
    try{await fn()}catch(e){setError(e instanceof Error?e.message:String(e))}finally{lock.current=false;setBusy('')}
  }
  function sync(r:Repo,config=false){
    setRepo(r);setBase(r.base);setPath(r.repo)
    select(old=>r.files.some(f=>f.path===old)?old:r.files[0]?.path||'')
    if(config){setExe(r.argv?.[0]||'');setArgs(JSON.stringify(r.argv?.slice(1)||[]))}
  }
  async function load(target:string,ref?:string,working=true){
    const r=await api<Repo>('repository',{path:target.trim(),base:ref?.trim()||null,include_working:working})
    if(repo&&repo.repo!==r.repo){setNotes('');setFilter('');select(r.files[0]?.path||'')}
    sync(r,true);setDraft(null);setEdit(false);setTab('Changes');switchRepo(false);setFilter('')
  }
  const applied=!!repo&&base===repo.base
  let arr:unknown
  try{arr=JSON.parse(args)}catch{arr=null}
  const valid=Array.isArray(arr)&&arr.every(s=>typeof s==='string')
  const saved=repo?.argv&&valid&&JSON.stringify([exe,...(arr as string[])])===JSON.stringify(repo.argv)
  const runReady=applied&&saved&&repo?.runner.available
  async function save(){
    if(!repo||!valid)return
    await api('settings',{path:repo.repo,executable:exe,args:arr})
    const fresh=await api<Repo>('repository',compare(repo))
    if(!same(repo,fresh))setDraft(null)
    sync(fresh,true);setNotice('Check saved. Review the command before running it.')
  }
  async function generate(runId:string|null){
    if(!repo||!applied)return
    setDraft(null)
    const r=await api<Repo>('repository',compare(repo))
    sync(r)
    if(!same(repo,r)){setDraft(null);setTab('Changes');throw Error('Repository changed. Review the refreshed comparison first.')}
    const d=await api<Draft>('drafts',{...compare(r),run_id:runId})
    setDraft(d);setTab('PR draft');setEdit(false)
  }
  const cancel=()=>{
    if(!ticket||busy)return
    void act('Cancelling',async()=>{await api('checks/'+ticket.id+'/cancel',{});setTicket(null);setNotice('Cancelled. No command ran.')})
  }
  async function approve(){
    if(!ticket||!repo)return
    try{
      const run=await api<Run>('checks/'+ticket.id+'/approve',{})
      setNotice('Check recorded · '+outcome(run))
      if(run.dirty&&!repo.include_working){
        sync(await api<Repo>('repository',compare(repo)))
        setOutput(await api<Run>('checks/'+run.id))
        setNotice('Include uncommitted changes to attach this check.')
      }else await generate(run.id)
    }finally{setTicket(null)}
  }
  function logs(id:string){void act('Loading output',async()=>setOutput(await api<Run>('checks/'+id)))}
  const files=repo?.files||[],shown=files.filter(f=>f.path.toLowerCase().includes(filter.toLowerCase()))
  const current=shown.find(f=>f.path===selected)||shown[0]
  const plus=files.reduce((s,f)=>s+(f.added||0),0),minus=files.reduce((s,f)=>s+(f.removed||0),0)
  const markdown=(notes.trim()?'## Reviewer notes\n\n'+notes.trim()+'\n\n':'')+(draft?.markdown||'')
  const disabled=!!busy
  async function exportDraft(download:boolean){
    if(!repo||!draft||!applied)return
    const latest=await api<Draft>('drafts',{...compare(repo),run_id:draft.run_id})
    if(latest.markdown!==draft.markdown){setDraft(null);throw Error('Comparison changed. Refresh the repository and regenerate the draft.')}
    if(download){
      const link=document.createElement('a')
      link.download=repo.name+'-pr.md';link.href=URL.createObjectURL(new Blob([markdown],{type:'text/markdown'}))
      link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000);setNotice('Markdown exported.')
    }else{await navigator.clipboard.writeText(markdown);setNotice('PR draft copied.')}
  }
  const generateButton=<button className="primary" disabled={disabled||!applied||!files.length} onClick={()=>void act('Generating',()=>generate(null))}><FileText/>Draft from diff</button>
  const picker=<form className="stack" onSubmit={e=>{e.preventDefault();void act('Opening repository',()=>load(path))}}>
    <label htmlFor="repo-path">Local repository</label>
    <div className="picker"><div className="inputIcon"><FolderGit2/><input id="repo-path" spellCheck={false} value={path} onChange={e=>setPath(e.target.value)} placeholder="~/projects/FlowCast" disabled={disabled}/></div>
      <button className="primary" disabled={disabled||!path.trim()}>Open repository<ArrowRight/></button></div>
    <small>Paste a local Git folder path. GitHub URLs are not supported.</small>
    {demo?.demo_ready?<button type="button" className="link" disabled={disabled} onClick={()=>void act('Opening demo',()=>load(demo.demo_path))}><Play/>Open demo<ChevronRight/></button>:
    demo&&<p className="hint">Create a demo with <code>python -m fixtures.create_demo</code> and refresh.</p>}
  </form>
  const message=(busy||error||notice)&&<div className={'msg '+(error?'alert':'')} role={error?'alert':'status'}>{error?<TriangleAlert/>:busy?<RefreshCw/>:<CheckCircle2/>}{error||busy||notice}</div>
  return <>
  <header><div className="wrap top">
    <div className="inline"><strong className="brand"><i><AudioLines/></i>BranchVoice</strong><span className="sep">/</span><span className="context">Developer</span></div>
    <div className="inline"><a href="/tasks" className="back"><ArrowLeft/>Personal OS</a><button className="icon" aria-label="Switch theme" onClick={()=>setDark(!dark)}>{dark?<Sun/>:<Moon/>}</button></div>
  </div></header>
  <main className="wrap">
    <div className="title"><div><h1>PR workspace</h1>{!repo&&<p>Review changes, verify checks and prepare your pull request.</p>}</div>
      {repo?<div className="inline"><button aria-label="Refresh comparison" disabled={disabled} onClick={()=>void act('Refreshing',()=>load(repo.repo,base,repo.include_working))}><RefreshCw/>Refresh</button>{generateButton}</div>:<span className="local"><Laptop/>Local Git</span>}
    </div>
    {!ticket&&!switching&&message}
    {!repo?<><section className="welcome card"><div className="intro"><div className="eyebrow"><GitPullRequest/> GET STARTED</div><h2>Open a repository</h2>{picker}</div>
      <div className="art"><Graph/><h3>Your code stays local</h3><p>Preview a diff without running commands. You decide which checks to approve.</p></div></section>
      <div className="guide">{[[<FileDiff/>,'Compare changes','Choose a base branch and inspect each patch.'],[<ShieldCheck/>,'Verify a check','Review the exact command before it runs.'],[<FileText/>,'Prepare a draft','Add context and copy or download Markdown.']].map(([icon,title,body],i)=><div key={i}><span>{icon}</span><div><h3>{title}</h3><p>{body}</p></div></div>)}</div></>:
    <>
    <section className="card repo">
      <div className="repotop"><div className="inline name"><span className="square"><FolderGit2/></span><div><h2>{repo.name}</h2><code className="path" title={repo.repo}>{repo.repo}</code></div></div>
        <button onClick={()=>{setError('');setNotice('');setPath(repo.repo);switchRepo(true)}} disabled={disabled}><ArrowRightLeft/>Switch repository</button></div>
      <div className="compare">
        <span className="branch"><GitBranch/>{repo.branch}</span><span className="hash"><GitCommitHorizontal/>{short(repo.commit)}</span>
        <form onSubmit={e=>{e.preventDefault();void act('Comparing',()=>load(repo.repo,base,repo.include_working))}}>
          <label htmlFor="base">Compare to</label><input id="base" value={base} spellCheck={false} disabled={disabled} onChange={e=>setBase(e.target.value)}/>
          {!applied&&<button disabled={disabled||!base.trim()}>Apply</button>}
        </form>
        <label className="toggle"><input type="checkbox" checked={working??repo.include_working} disabled={disabled||!applied} onChange={e=>{const on=e.target.checked;setWorking(on);void act('Comparing',()=>load(repo.repo,repo.base,on)).finally(()=>setWorking(null))}}/>Include uncommitted changes</label>
      </div></section>
    {!applied&&<p className="hint">Apply the new base before drafting. Currently showing {repo.base}.</p>}
    <nav aria-label="PR views">{(['Changes','Checks','PR draft'] as View[]).map((v,i)=><button key={v} aria-pressed={tab===v} onClick={()=>{setTab(v);setError('');setNotice('')}} disabled={disabled}>
      {[<FileDiff/>,<ShieldCheck/>,<FileText/>][i]}{v}{i<2&&<span className="count">{i===0?files.length:repo.history.length}</span>}</button>)}</nav>
    {tab==='Changes'&&<section className="card split">
      <div className="files"><div className="bar"><h2>Changed files</h2><span className="delta" title="Tracked lines"><b>+{plus}</b> <em>−{minus}</em></span></div>
        <div className="inputIcon find"><Search/><input aria-label="Filter files" placeholder="Filter files" value={filter} onChange={e=>setFilter(e.target.value)}/></div>
        <div className="list">{shown.map(f=><button key={f.path} className="file" aria-pressed={current?.path===f.path} onClick={()=>select(f.path)}>
          <span title={states[f.status]} className={'flag '+(f.status==='?'?'new':f.status)}>{f.status}</span><span className="filename">{nameOf(f.path)}{f.path.includes('/')&&<small>{f.path.slice(0,f.path.lastIndexOf('/'))}</small>}</span>
          {f.added!==null&&<span className="delta"><b>+{f.added}</b> <em>−{f.removed}</em></span>}</button>)}
          {!shown.length&&<p className="pad">{files.length?'No matching files.':'No changes in this comparison.'}</p>}</div>
      </div>
      {current?<PatchView repo={repo} file={current.path}/>:<div className="center"><FileDiff/>{files.length?'Try a different filter.':'Choose a different base or include uncommitted changes.'}</div>}
    </section>}
    {tab==='Checks'&&<div className="pair">
      <section className="card"><div className="bar"><h2><Settings2/>Configured check</h2></div><div className="inside stack">
        {repo.demo_argv&&<label>Demo scenario<select disabled={disabled} value={valid&&JSON.stringify([exe,...(arr as string[]).slice(0,-1)])===JSON.stringify(repo.demo_argv.slice(0,-1))?(arr as string[]).at(-1):''}
          onChange={e=>{setExe(repo.demo_argv![0]);setArgs(JSON.stringify([...repo.demo_argv!.slice(1,-1),e.target.value]))}}>
          <option value="" disabled>Custom</option><option value="pass">Passing check</option><option value="fail">Failing check</option><option value="skip">Check with a skipped test</option></select></label>}
        <label>Executable<input disabled={disabled} placeholder="python" value={exe} onChange={e=>setExe(e.target.value)}/></label>
        <label>Arguments · JSON array<textarea disabled={disabled} spellCheck={false} placeholder='["-m","pytest","-q"]' value={args} onChange={e=>setArgs(e.target.value)}/></label>
        {!valid&&<span className="bad">Enter a JSON list of strings.</span>}
        <div className="hint"><strong>{repo.runner.label}</strong><p>{repo.runner.reason||'Review the command and revision before execution.'}</p>
          {repo.dirty&&!repo.include_working&&<p>Checks use the current working tree. Include local changes to attach this output.</p>}</div>
        <div className="inline"><button disabled={disabled||!valid||!exe.trim()||!!saved} onClick={()=>void act('Saving check',save)}>{saved?'Saved':'Save check'}</button>
          <button className="primary" disabled={disabled||!runReady} onClick={()=>void act('Preparing approval',async()=>setTicket(await api<Run>('checks/preview',{path:repo.repo})))}><Play/>Run configured check</button></div>
      </div></section>
      <section className="card"><div className="bar"><h2><History/>Recent check runs</h2></div>
        {!repo.history.length&&<p className="pad">No runs yet. Drafting from the diff works without a check.</p>}
        {repo.history.map(r=><div key={r.id} className="inside stack run">
          <div className="inline"><b className={outcome(r)==='Passed'?'good':'bad'}>{outcome(r)}</b><code>{short(r.commit_id)}</code><small>{stamp(r.started_at)}</small></div>
          <div className="inline"><button disabled={disabled} onClick={()=>logs(r.id)}><Terminal/>Output</button>
          <button disabled={disabled||!applied||!['completed','timed_out','error','runner_error'].includes(r.status)||r.commit_id!==repo.commit||r.branch!==repo.branch||(!repo.include_working&&!!r.dirty)}
            onClick={()=>void act('Attaching evidence',()=>generate(r.id))}>Use in draft</button></div></div>)}
      </section>
    </div>}
    {tab==='PR draft'&&<div className="pair draft">
      <section className="card"><div className="bar"><h2><FileText/>Pull request description</h2>{draft&&<button onClick={()=>setEdit(!edit)}><CodeXml/>{edit?'Preview':'Markdown'}</button>}</div>
        {draft?<>{edit?<pre className="raw" aria-label="PR draft text">{markdown}</pre>:<Markdown value={markdown}/>}
        <div className="bar actions"><button className="primary" disabled={!applied||disabled} onClick={()=>void act('Copying',()=>exportDraft(false))}><Clipboard/>Copy PR draft</button>
        <button disabled={!applied||disabled} onClick={()=>void act('Exporting',()=>exportDraft(true))}><Download/>Save .md</button></div></>:
        <div className="center"><FileText/>{files.length?'Generate your draft from the current comparison.':'No changes to draft yet.'}{generateButton}</div>}
      </section>
      <section className="card"><div className="bar"><h2>Reviewer notes</h2></div>
        <div className="stack inside"><textarea className="notes" aria-label="Reviewer notes" value={notes} disabled={disabled} onChange={e=>setNotes(e.target.value)} placeholder="Why did this change? What should reviewers look for?"/>
        <small>Notes appear above the generated summary. They stay in this tab until you switch repositories or reload.</small>
        <hr/><h3>Check evidence</h3>
        {draft?.run_id?<button onClick={()=>logs(draft.run_id!)} disabled={disabled}><Terminal/>Open attached output</button>:<p>No check attached. You can add a run from Checks.</p>}
        <button disabled={disabled} onClick={()=>setTab('Checks')}><ShieldCheck/>Review checks</button>
        <small>Copying or downloading a draft does not publish a GitHub PR.</small></div>
      </section>
    </div>}
    </>}
  </main>
  {switching&&<Modal title="Switch repository" close={()=>{if(!busy){switchRepo(false);setPath(repo?.repo||'');setError('')}}}>{message}{picker}</Modal>}
  {ticket&&<Modal title="Approve check run" close={cancel}>
    {message}<p>Review the exact command for this repository snapshot.</p><pre>{ticket.command}</pre>
    <dl><dt>Repository</dt><dd>{ticket.repo}</dd><dt>Revision</dt><dd>{ticket.branch} · {ticket.commit_id} · {ticket.dirty?'Uncommitted changes':'Clean tree'}</dd>
    <dt>Runner</dt><dd>{ticket.runner==='fixture'?'Built-in demo only':'Isolated Docker'} {ticket.image}</dd><dt>Directory</dt><dd>{ticket.cwd}</dd></dl>
    <div className="inline"><button disabled={disabled} data-safe onClick={cancel}>Cancel</button>
    <button className="primary" disabled={disabled} onClick={()=>void act('Running check',approve)}><Check/>Approve and run</button></div>
  </Modal>}
  {output&&<Modal title="Check output" close={()=>setOutput(null)}>
    <strong>{outcome(output)} · exit {output.exit_code??'—'}</strong>
    <dl><dt>Run</dt><dd>{output.id}</dd><dt>Repository</dt><dd>{output.repo}</dd><dt>Revision</dt><dd>{output.branch} · {output.commit_id} · {output.dirty?'Uncommitted changes':'Clean tree'}</dd>
    <dt>Command</dt><dd>{output.command}</dd><dt>Directory</dt><dd>{output.cwd}</dd><dt>Started</dt><dd>{stamp(output.started_at)}</dd><dt>Finished</dt><dd>{stamp(output.finished_at)}</dd></dl>
    {output.detail&&<p>{output.detail}</p>}{(['stdout','stderr'] as const).map(k=><div key={k}><h3>{k} <a href={'/api/checks/'+output.id+'/logs/'+k} download>Save raw</a></h3><pre>{output[k]||'(empty)'}</pre></div>)}
  </Modal>}
  </>
}
createRoot(document.getElementById('root')!).render(<Desk/>)
