import { lazy, Suspense } from 'react'
import type { AgentState } from '../../agentState'
const VoiceGlobe3D = lazy(() => import('../three/VoiceGlobe3D'))
const silent = () => null
export function Globe({ state = 'IDLE', sample = silent }: { state?: AgentState; sample?: () => number | null }) {
  return <Suspense fallback={<div className="globe-skeleton" aria-label="Loading voice globe"><span/><span/><span/></div>}><VoiceGlobe3D state={state} sampleAudio={sample}/></Suspense>
}
