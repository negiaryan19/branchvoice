export type AgentState = 'IDLE' | 'LISTENING' | 'QUEUED' | 'PLANNING' | 'READ_EXECUTION' | 'AWAITING_APPROVAL' | 'APPROVED' | 'EXECUTING_WRITE' | 'RECONCILING' | 'VERIFIED' | 'FAILED' | 'CANCELLED'

export const stateAppearance: Record<AgentState, { color: string; secondary: string; label: string; noise: number; speed: number }> = {
  IDLE: { color: '#10F5A0', secondary: '#059669', label: 'Ready when you are', noise: .04, speed: .08 },
  LISTENING: { color: '#10F5A0', secondary: '#14F1D9', label: 'Listening to your voice', noise: .1, speed: .08 },
  QUEUED: { color: '#14F1D9', secondary: '#059669', label: 'Waiting in queue', noise: .04, speed: .08 },
  PLANNING: { color: '#14F1D9', secondary: '#10F5A0', label: 'Putting the pieces together', noise: .06, speed: .28 },
  READ_EXECUTION: { color: '#14F1D9', secondary: '#10F5A0', label: 'Reading the pinned change', noise: .06, speed: .28 },
  AWAITING_APPROVAL: { color: '#F59E0B', secondary: '#D97706', label: 'Your approval. Your control.', noise: .025, speed: .025 },
  APPROVED: { color: '#10F5A0', secondary: '#14F1D9', label: 'Approval recorded', noise: .04, speed: .08 },
  EXECUTING_WRITE: { color: '#10F5A0', secondary: '#14F1D9', label: 'Running the approved command', noise: .07, speed: .2 },
  RECONCILING: { color: '#A855F7', secondary: '#EAB308', label: 'Reconciling the last action', noise: .11, speed: .045 },
  VERIFIED: { color: '#10F5A0', secondary: '#14F1D9', label: 'Evidence, ready to hand off', noise: .02, speed: .08 },
  FAILED: { color: '#F43F5E', secondary: '#F59E0B', label: 'A failure worth looking at', noise: .05, speed: .04 },
  CANCELLED: { color: '#F43F5E', secondary: '#F43F5E', label: 'Cancelled. Nothing executed.', noise: .02, speed: .025 },
}
