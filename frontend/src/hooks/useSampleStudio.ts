import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { demoReducer, newSession, parseSampleHistory, type SampleRun } from '../lib/demo'

const HISTORY_KEY = 'branchvoice.sample-history.v1'
export function useSampleStudio() {
  const [session, dispatch] = useReducer(demoReducer, undefined, newSession)
  const [history, setHistory] = useState<SampleRun[]>(() => {
    try { return parseSampleHistory(localStorage.getItem(HISTORY_KEY)) } catch { return [] }
  })
  const historyRef = useRef(history)
  const [storageNotice, setStorageNotice] = useState('')
  const [profile, setProfile] = useState(() => {
    try { return sessionStorage.getItem('branchvoice.demo-name')?.slice(0,60) ?? '' } catch { return '' }
  })
  const enter = useCallback((name: string) => {
    const clean = name.trim().slice(0,60)
    setProfile(clean)
    try { sessionStorage.setItem('branchvoice.demo-name',clean) } catch { /* In-memory session remains available. */ }
    location.hash = '/workspace'
  }, [])
  const save = useCallback((run: SampleRun) => {
    const updated = [run, ...historyRef.current.filter(item => item.id !== run.id)].slice(0,25)
    historyRef.current = updated
    setHistory(updated)
    try {
      localStorage.setItem(HISTORY_KEY,JSON.stringify(updated))
      setStorageNotice('Saved in this browser.')
    } catch { setStorageNotice('Browser storage unavailable. This sample is kept only while this page is open.') }
  }, [])
  useEffect(() => { setStorageNotice('') }, [session.run?.id])
  useEffect(() => {
    if (session.phase !== 'running') return
    // A deliberate visual simulation, not a worker or execution timer.
    const timer = setTimeout(() => dispatch({ type: 'finish', id: crypto.randomUUID(), createdAt: new Date().toISOString() }), 1400)
    return () => clearTimeout(timer)
  }, [session.phase])
  const open = useCallback((run: SampleRun) => {
    dispatch({ type: 'open', run })
    location.hash = '/workspace'
  }, [])
  return { session, dispatch, history, save, open, profile, enter, storageNotice }
}
export type StudioController = ReturnType<typeof useSampleStudio>
