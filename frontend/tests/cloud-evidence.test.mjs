import test from 'node:test'
import assert from 'node:assert/strict'
import { evidenceDraft, eventLine, eventState } from '../src/lib/cloudEvidence.ts'

test('pending or absent receipts say Check not run',()=>{
  assert.match(evidenceDraft('Run backend tests',null),/Check not run/)
  assert.match(evidenceDraft('Run backend tests',{status:'PENDING'}),/Check not run/)
})

test('final receipt draft quotes exact command SHA and exit code',()=>{
  const draft=evidenceDraft('Run backend tests',{
    status:'COMPLETED',command:'pytest tests/backend -q',commit_sha:'a'.repeat(40),exit_code:1,detail:'',
  })
  assert.match(draft,/pytest tests\/backend -q/)
  assert.match(draft,/a{40}/)
  assert.match(draft,/Exit code: 1/)
  assert.doesNotMatch(draft,/passed/)
})

test('execution log events stay terminal lines without changing job state',()=>{
  const event={type:'EXECUTION_LOG',payload:{stream:'stderr',text:'failure\n'}}
  assert.equal(eventState(event),'EXECUTING')
  assert.equal(eventLine(event),'[stderr] failure\n')
})
