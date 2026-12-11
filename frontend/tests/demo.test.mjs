import { test } from 'node:test'
import assert from 'node:assert/strict'
import { demoReducer, newSession, COMMIT_A, COMMIT_B, draftMarkdown, parseSampleHistory } from '../src/lib/demo.ts'

const event = {type:'finish',id:'sample-1',createdAt:'2026-12-11T08:00:00.000Z'}
function complete(scenario='failing') {
  let state=demoReducer(newSession(),{type:'load-example'})
  state=demoReducer(state,{type:'scenario',value:scenario})
  state=demoReducer(state,{type:'review'})
  state=demoReducer(state,{type:'approve'})
  return demoReducer(state,event)
}
test('receipt creation requires intent, review, and explicit approval',()=>{
  let state=newSession()
  for (const action of [{type:'review'},{type:'approve'},event]) state=demoReducer(state,action)
  assert.equal(state.phase,'idle'); assert.equal(state.run,null)
  state=demoReducer(state,{type:'load-example'})
  state=demoReducer(state,event)
  assert.equal(state.run,null)
})
test('rejection cannot produce a receipt even after a stale completion callback',()=>{
  let state=demoReducer(newSession(),{type:'load-example'})
  state=demoReducer(state,{type:'review'})
  state=demoReducer(state,{type:'cancel'})
  state=demoReducer(state,event)
  assert.equal(state.phase,'cancelled'); assert.equal(state.run,null)
})
test('approved intent, scenario and commit remain pinned if HEAD moves',()=>{
  let state=demoReducer(newSession(),{type:'load-example'})
  const original=state.why
  state=demoReducer(state,{type:'review'})
  state=demoReducer(state,{type:'approve'})
  state=demoReducer(state,{type:'edit',field:'why',value:'changed'})
  state=demoReducer(state,{type:'scenario',value:'passing'})
  state=demoReducer(state,{type:'move-head'})
  state=demoReducer(state,event)
  assert.equal(state.run.commit,COMMIT_A); assert.equal(state.run.head,COMMIT_B)
  assert.equal(state.run.draft.why,original); assert.equal(state.run.scenario,'failing')
  assert.match(draftMarkdown(state.run),/HEAD moved/)
})
test('copied draft preserves failure and sample provenance even if receipt text is edited',()=>{
  let state=complete()
  assert.match(state.run.draft.tested,/14 passed · 1 failed · Exit 1/)
  state=demoReducer(state,{type:'edit-draft',field:'tested',value:'My edited notes'})
  const markdown=draftMarkdown(state.run)
  assert.match(markdown,/illustrative, not execution evidence/)
  assert.match(markdown,/My edited notes/)
  assert.equal((markdown.match(/^## /gm)||[]).length,4)
})
test('passing sample and history validation handle corrupt or untrusted browser data',()=>{
  const run=complete('passing').run
  assert.match(run.draft.tested,/15 passed · 0 failed · Exit 0/)
  assert.deepEqual(parseSampleHistory('{broken'),[])
  assert.deepEqual(parseSampleHistory(JSON.stringify([{...run,source:'runner'}])),[])
  assert.deepEqual(parseSampleHistory(JSON.stringify([{...run,draft:{why:2}}])),[])
  assert.deepEqual(parseSampleHistory(JSON.stringify([run])),[run])
})
