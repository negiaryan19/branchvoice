export type DemoPhase = 'idle' | 'approval' | 'running' | 'complete' | 'cancelled'
export type Scenario = 'passing' | 'failing'
export type Draft = { why: string; closerLook: string; codeChanges: string; tested: string }
export type SampleRun = {
  id: string
  createdAt: string
  source: 'sample'
  commit: string
  head: string
  scenario: Scenario
  draft: Draft
}
export type DemoSession = {
  phase: DemoPhase
  why: string
  closerLook: string
  scenario: Scenario
  approvedWhy: string
  approvedCloserLook: string
  approvedScenario: Scenario
  head: string
  run: SampleRun | null
}
export type DemoAction =
  | { type: 'edit'; field: 'why' | 'closerLook'; value: string }
  | { type: 'scenario'; value: Scenario }
  | { type: 'load-example' }
  | { type: 'review' }
  | { type: 'approve' }
  | { type: 'cancel' }
  | { type: 'finish'; id: string; createdAt: string }
  | { type: 'move-head' }
  | { type: 'open'; run: SampleRun }
  | { type: 'edit-draft'; field: keyof Draft; value: string }
  | { type: 'reset' }

export const COMMIT_A = '8f3a91c'.padEnd(40, '0')
export const COMMIT_B = 'b72e104'.padEnd(40, '0')
export const COMMAND = 'pytest tests/backend -q'
export const EXAMPLE_WHY = 'Do requests ek saath aa rahi thi, isliye Redis lock add kiya. The lock prevents both requests from refreshing the same token.'
export const EXAMPLE_CONCERN = 'Please look closely at token refresh when the lock expires while a request is still running.'
export const SAMPLE_CHANGES = [
  { path: 'backend/auth/refresh.py', status: 'Modified', added: 28, removed: 9, note: 'Guard concurrent token refresh with a Redis lock.' },
  { path: 'tests/backend/test_refresh.py', status: 'Modified', added: 42, removed: 3, note: 'Exercise concurrent requests and lock expiry.' },
]
export const newSession = (): DemoSession => ({
  phase: 'idle', why: '', closerLook: '', scenario: 'failing',
  approvedWhy: '', approvedCloserLook: '', approvedScenario: 'failing', head: COMMIT_A, run: null,
})
export function sampleReceipt(scenario: Scenario) {
  return { passed: scenario === 'passing' ? 15 : 14, failed: scenario === 'passing' ? 0 : 1, exitCode: scenario === 'passing' ? 0 : 1, duration: 18.4 }
}
export function createSampleDraft(why: string, closerLook: string, scenario: Scenario): Draft {
  const receipt = sampleReceipt(scenario)
  return {
    why: why.trim(), closerLook: closerLook.trim() || 'No reviewer concern supplied.',
    codeChanges: SAMPLE_CHANGES.map(file => `${file.path}: ${file.note}`).join('\n'),
    tested: `ILLUSTRATIVE SAMPLE — no command executed.\nCommand: ${COMMAND}\nPinned commit: ${COMMIT_A}\n${receipt.passed} passed · ${receipt.failed} failed · Exit ${receipt.exitCode} · ${receipt.duration}s${receipt.failed ? '\nFailure: test_refresh_after_lock_expiry. Review the expired-lock path before merging.' : ''}`,
  }
}
export function draftMarkdown(run: SampleRun): string {
  return `> BranchVoice sample draft. Repository changes and test results below are illustrative, not execution evidence.\n${run.head !== run.commit ? `> HEAD moved to ${run.head}. This sample receipt remains pinned to ${run.commit}; a new run is required.\n` : ''}\n## Why\n${run.draft.why}\n\n## Closer Look\n${run.draft.closerLook}\n\n## Code Changes\n${run.draft.codeChanges}\n\n## What Was Tested\n${run.draft.tested}\n`
}
export function demoReducer(session: DemoSession, action: DemoAction): DemoSession {
  switch (action.type) {
    case 'edit': return session.phase === 'idle' ? { ...session, [action.field]: action.value } : session
    case 'scenario': return session.phase === 'idle' ? { ...session, scenario: action.value } : session
    case 'load-example': return session.phase === 'idle' ? { ...session, why: EXAMPLE_WHY, closerLook: EXAMPLE_CONCERN } : session
    case 'review': return session.phase === 'idle' && session.why.trim() ? { ...session, phase: 'approval' } : session
    case 'approve': return session.phase === 'approval' ? { ...session, phase: 'running', approvedWhy: session.why, approvedCloserLook: session.closerLook, approvedScenario: session.scenario } : session
    case 'cancel': return session.phase === 'approval' ? { ...session, phase: 'cancelled' } : session
    case 'finish': return session.phase === 'running' ? { ...session, phase: 'complete', run: {
      id: action.id, createdAt: action.createdAt, source: 'sample', commit: COMMIT_A, head: session.head,
      scenario: session.approvedScenario,
      draft: createSampleDraft(session.approvedWhy, session.approvedCloserLook, session.approvedScenario),
    } } : session
    case 'move-head': return { ...session, head: COMMIT_B, run: session.run ? { ...session.run, head: COMMIT_B } : null }
    case 'open': return { ...newSession(), phase: 'complete', head: action.run.head, run: action.run }
    case 'edit-draft': return session.run ? { ...session, run: { ...session.run, draft: { ...session.run.draft, [action.field]: action.value } } } : session
    case 'reset': return newSession()
  }
}

export function parseSampleHistory(serialized: string | null): SampleRun[] {
  try {
    const rows: unknown = JSON.parse(serialized ?? '[]')
    if (!Array.isArray(rows)) return []
    return rows.filter((value): value is SampleRun => {
      if (!value || typeof value !== 'object') return false
      const row = value as Partial<SampleRun>
      return row.source === 'sample' && typeof row.id === 'string' && row.id.length <= 100 &&
        typeof row.createdAt === 'string' && Number.isFinite(Date.parse(row.createdAt)) &&
        row.commit === COMMIT_A && (row.head === COMMIT_A || row.head === COMMIT_B) &&
        (row.scenario === 'passing' || row.scenario === 'failing') && !!row.draft &&
        ['why','closerLook','codeChanges','tested'].every(key => typeof row.draft?.[key as keyof Draft] === 'string' && row.draft[key as keyof Draft].length <= 20000)
    }).slice(0, 25)
  } catch { return [] }
}
