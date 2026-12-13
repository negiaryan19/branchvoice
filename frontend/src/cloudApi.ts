export interface CloudJob { id:string; status:string; events_url:string }
export interface ApprovalSnapshot {
  approval_id:string; job_id:string; step_id:number; job_status:string; step_status:string;
  repo:string; branch:string; commit_sha:string; command:string;
  decision:'PENDING'|'APPROVED'|'REJECTED'; decided_at:string|null; created_at:string; events_url:string;
}
export interface ExecutionReceipt {
  receipt_id:string; job_id:string; approval_id:string; step_id:number; repo:string; branch:string;
  commit_sha:string; command:string; status:'PENDING'|'RUNNING'|'COMPLETED'|'FAILED'|'STALE';
  runner:string|null; local_run_id:string|null; exit_code:number|null; stdout:string; stderr:string;
  detail:string; created_at:string; started_at:string|null; finished_at:string|null;
}
export interface JobEvent { type:string; payload:Record<string,unknown> }

export async function cloudApi<T>(path:string, options:RequestInit = {}):Promise<T> {
  const response = await fetch('/api/v1/' + path.replace(/^\//,''), options)
  let data: unknown
  try { data = await response.json() } catch { data = {} }
  if (!response.ok) {
    const detail = typeof data === 'object' && data && 'detail' in data && typeof data.detail === 'string'
      ? data.detail : `Request failed (${response.status})`
    throw new Error(detail)
  }
  return data as T
}

export function jsonRequest(body:unknown):RequestInit {
  return {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}
}
