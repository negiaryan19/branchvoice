import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { MotionConfig, motion } from 'framer-motion'
import { useSampleStudio } from './hooks/useSampleStudio'
import { StudioShell, type StudioView } from './components/product/StudioShell'
import { LandingPage } from './pages/LandingPage'
import { LoginPage } from './pages/LoginPage'
import { WorkspacePage } from './pages/WorkspacePage'
import { HistoryPage } from './pages/HistoryPage'
import { IntegrationsPage } from './pages/IntegrationsPage'
import './index.css'

type Route = StudioView | 'landing' | 'login'
function readRoute(): Route {
  const path = location.hash.split('?')[0]
  if (path === '#/login') return 'login'
  if (path === '#/workspace') return 'workspace'
  if (path === '#/history') return 'history'
  if (path === '#/integrations') return 'integrations'
  return 'landing'
}
function App() {
  const [route,setRoute] = useState<Route>(readRoute)
  const [cloud,setCloud] = useState('checking')
  const studio = useSampleStudio()
  useEffect(() => {
    const change = () => setRoute(readRoute())
    addEventListener('hashchange',change)
    return () => removeEventListener('hashchange',change)
  }, [])
  useEffect(() => {
    document.title = `BranchVoice · ${route === 'landing' ? 'Your branch. Your voice.' : route.charAt(0).toUpperCase()+route.slice(1)}`
    if (!location.hash.includes('?section=')) scrollTo({top:0,behavior:'instant'})
  }, [route])
  useEffect(() => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(),5000)
    fetch('/api/v1/ready',{signal:controller.signal}).then(async response => {
      const body = await response.json()
      setCloud(response.ok && body.status === 'ready' ? 'ready' : 'offline')
    }).catch(() => setCloud('offline')).finally(() => clearTimeout(timer))
    return () => { controller.abort(); clearTimeout(timer) }
  }, [])
  const startDemo = () => {
    studio.dispatch({type:'reset'})
    studio.dispatch({type:'load-example'})
    location.hash='/workspace'
  }
  const content = route === 'landing' ? <LandingPage startDemo={startDemo}/> : route === 'login' ? <LoginPage enter={studio.enter}/> : <StudioShell view={route} profile={studio.profile} cloud={cloud}>{route === 'workspace' ? <WorkspacePage studio={studio}/> : route === 'history' ? <HistoryPage studio={studio}/> : <IntegrationsPage cloud={cloud}/>}</StudioShell>
  return <MotionConfig reducedMotion="user"><motion.div key={route} initial={{opacity:0}} animate={{opacity:1}} transition={{duration:.18}}>{content}</motion.div></MotionConfig>
}
createRoot(document.getElementById('root')!).render(<App/> )
