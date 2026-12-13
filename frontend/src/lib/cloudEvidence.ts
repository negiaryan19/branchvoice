import type { ExecutionReceipt, JobEvent } from '../cloudApi'

export function eventState(event:JobEvent):string {
  return event.type === 'EXECUTION_LOG' ? 'EXECUTING' : event.type
}

export function evidenceDraft(intent:string, receipt:ExecutionReceipt|null):string {
  const lines = ['## Why','',intent.trim() || 'No intent supplied.','','## What Was Tested','']
  if (!receipt || receipt.status === 'PENDING' || receipt.status === 'RUNNING') {
    lines.push('Check not run')
  } else {
    lines.push(`Command: ${receipt.command}`)
    lines.push(`Pinned commit: ${receipt.commit_sha}`)
    lines.push(`Receipt status: ${receipt.status}`)
    lines.push(`Exit code: ${receipt.exit_code === null ? 'Unavailable' : receipt.exit_code}`)
    if (receipt.detail) lines.push(`Detail: ${receipt.detail}`)
  }
  return lines.join('\n') + '\n'
}

export function eventLine(event:JobEvent):string {
  if (event.type === 'EXECUTION_LOG') {
    const stream = event.payload.stream === 'stderr' ? 'stderr' : 'stdout'
    return `[${stream}] ${String(event.payload.text ?? '')}`
  }
  const detail = event.payload.detail ? ` · ${String(event.payload.detail)}` : ''
  return `${event.type}${detail}`
}
