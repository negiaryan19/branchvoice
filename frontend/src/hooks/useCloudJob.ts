import { useCallback, useEffect, useRef, useState } from 'react'
import { cloudApi, jsonRequest, type ApprovalSnapshot, type CloudJob, type ExecutionReceipt, type JobEvent } from '../cloudApi'
import { eventLine, eventState } from '../lib/cloudEvidence'

const STORAGE_KEY = 'branchvoice.active-cloud-job.v1'

interface SubmitInput { input_text:string; repo:string; branch:string; commit_sha:string }

export function useCloudJob() {
  const [job,setJob] = useState<CloudJob|null>(() => {
    try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null') as CloudJob|null } catch { return null }
  })
  const [state,setState] = useState(job?.status || 'IDLE')
  const [approval,setApproval] = useState<ApprovalSnapshot|null>(null)
  const [receipt,setReceipt] = useState<ExecutionReceipt|null>(null)
  const [logs,setLogs] = useState<string[]>([])
  const [cursor,setCursor] = useState('0')
  const [connection,setConnection] = useState<'idle'|'live'|'reconnecting'>('idle')
  const [error,setError] = useState('')
  const source = useRef<EventSource|null>(null)

  const fetchReceipt = useCallback(async (jobId:string) => {
    try { setReceipt(await cloudApi<ExecutionReceipt>(`jobs/${jobId}/receipt`)) }
    catch (reason) {
      if (!(reason instanceof Error) || !reason.message.includes('No execution receipt')) throw reason
    }
  }, [])

  useEffect(() => {
    source.current?.close()
    if (!job) { setConnection('idle'); return }
    localStorage.setItem(STORAGE_KEY,JSON.stringify(job))
    const events = new EventSource(job.events_url)
    source.current = events
    events.onopen = () => setConnection('live')
    events.onerror = () => setConnection('reconnecting')
    events.addEventListener('job', event => {
      const message = event as MessageEvent<string>
      try {
        const body = JSON.parse(message.data) as JobEvent
        if (message.lastEventId) setCursor(message.lastEventId)
        setState(eventState(body))
        setLogs(lines => [...lines,eventLine(body)].slice(-500))
        if (body.type === 'AWAITING_APPROVAL') {
          void cloudApi<ApprovalSnapshot>(`jobs/${job.id}/approval`).then(setApproval).catch(reason => setError(String(reason)))
        }
        if (['APPROVED','EXECUTING','VERIFIED','FAILED'].includes(body.type)) {
          void fetchReceipt(job.id).catch(reason => setError(reason instanceof Error ? reason.message : 'Receipt unavailable'))
        }
        if (body.type === 'CANCELLED') setApproval(current => current ? {...current,decision:'REJECTED',job_status:'CANCELLED'} : current)
      } catch { setError('The event stream returned invalid data.') }
    })
    return () => events.close()
  }, [job,fetchReceipt])

  const submit = useCallback(async (input:SubmitInput) => {
    source.current?.close(); setError(''); setApproval(null); setReceipt(null); setLogs([]); setCursor('0'); setState('QUEUED')
    try {
      const created = await cloudApi<CloudJob>('jobs',jsonRequest({
        input_text:input.input_text,input_mode:'text',
        repo_context:{repo:input.repo,branch:input.branch,commit_sha:input.commit_sha},
      }))
      setJob(created)
    } catch (reason) {
      setState('FAILED'); setError(reason instanceof Error ? reason.message : 'Job submission failed')
    }
  }, [])

  const decide = useCallback(async (decision:'APPROVED'|'REJECTED') => {
    if (!job || !approval) return
    setError('')
    try {
      const value = await cloudApi<ApprovalSnapshot>(
        `jobs/${job.id}/approvals/${approval.approval_id}`,jsonRequest({decision}),
      )
      setApproval(value); setState(value.job_status)
      if (decision === 'APPROVED') await fetchReceipt(job.id)
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Decision failed') }
  }, [job,approval,fetchReceipt])

  const reset = useCallback(() => {
    source.current?.close(); localStorage.removeItem(STORAGE_KEY)
    setJob(null); setState('IDLE'); setApproval(null); setReceipt(null); setLogs([]); setCursor('0'); setError(''); setConnection('idle')
  }, [])

  return {job,state,approval,receipt,logs,cursor,connection,error,submit,decide,reset}
}
