export interface Runner {
  kind: string
  available: boolean
  label: string
  reason?: string
}
export interface RunListItem {
  id: string
  status: string
  exit_code: number | null
  started_at: string | null
  branch: string
  commit_id: string
  dirty: boolean | number
}
export interface Run extends RunListItem {
  repo: string
  cwd: string
  runner: string
  image: string | null
  argv: string[]
  command: string
  created_at: string
  finished_at: string | null
  detail: string
  stdout?: string
  stderr?: string
}
export interface Repo {
  repo: string
  name: string
  branch: string
  commit: string
  base: string
  merge_base: string
  dirty: boolean
  include_working: boolean
  files: {path: string; status: string; added: number | null; removed: number | null}[]
  argv: string[] | null
  demo_argv: string[] | null
  runner: Runner
  history: RunListItem[]
}
export interface Draft { markdown: string; run_id: string | null }

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch('/api/' + path, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'The request was rejected.')
  return data as T
}
