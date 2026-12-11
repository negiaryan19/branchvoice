import { Component, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { AdaptiveDpr } from '@react-three/drei'
import { Bloom, EffectComposer } from '@react-three/postprocessing'
import { AdditiveBlending, BackSide, Color, Group, Mesh, MeshBasicMaterial, MathUtils, Vector2 } from 'three'
import gsap from 'gsap'
import { type AgentState, stateAppearance } from '../../agentState'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { makeLandTexture } from './landTexture'
import { globeVertex, globeFragment, haloVertex, haloFragment } from './shaders/globeShaders'

type Props = { state: AgentState; sampleAudio: () => number | null }

function EarthFallback({ state }: { state: AgentState }) {
  return <svg className="earth-fallback" viewBox="0 0 440 440" role="img" aria-label={`${stateAppearance[state].label}. Static globe fallback.`}>
    <g fill="none" stroke="currentColor" strokeWidth=".7">
      <circle cx="220" cy="220" r="142" strokeWidth="1.5" />
      {[32,72,112].map(radius => <ellipse key={radius} cx="220" cy="220" rx={radius} ry="142" opacity=".5" />)}
      {[110,155,220,285,330].map(y => <path key={y} d={`M ${220-Math.sqrt(142**2-(y-220)**2)} ${y} Q 220 ${y+24} ${220+Math.sqrt(142**2-(y-220)**2)} ${y}`} opacity=".45" />)}
      <ellipse cx="220" cy="220" rx="187" ry="56" transform="rotate(-28 220 220)" opacity=".6" />
      <ellipse cx="220" cy="220" rx="177" ry="72" transform="rotate(36 220 220)" opacity=".3" />
      <path d="M210 112l-17 25 14 18-22 18 3 28 23 8 11 39 25 40 17-22 11-37-18-24 28-13-9-25-33-2-14-26 5-22z" fill="currentColor" fillOpacity=".09" strokeDasharray="2 3" />
    </g>
  </svg>
}

class WebGLBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() { return this.state.failed ? this.props.fallback : this.props.children }
}

function ContextGuard({ onLost }: { onLost: () => void }) {
  const gl = useThree(s => s.gl)
  useEffect(() => {
    const lost = (event: Event) => { event.preventDefault(); onLost() }
    gl.domElement.addEventListener('webglcontextlost', lost)
    return () => gl.domElement.removeEventListener('webglcontextlost', lost)
  }, [gl, onLost])
  return null
}

function Earth({ state, sampleAudio, pointer, onFrame }: Props & { pointer: React.RefObject<Vector2>; onFrame: (delta: number) => void }) {
  const group = useRef<Group>(null)
  const sphere = useRef<Mesh>(null)
  const ringA = useRef<Group>(null)
  const ringB = useRef<Group>(null)
  const pulse = useRef<Mesh>(null)
  const ringMaterial = useRef<MeshBasicMaterial>(null)
  const pulseMaterial = useRef<MeshBasicMaterial>(null)
  const elapsed = useRef(0)
  const phase = useRef(0)
  const motion = useRef({ speed: .08, pulse: 0, glitch: 0 })
  const land = useMemo(makeLandTexture, [])
  const uniforms = useMemo(() => ({
    uTime: { value: 0 }, uAudioLevel: { value: 0 }, uNoiseAmp: { value: .04 },
    uColor: { value: new Color('#10F5A0') }, uSecondary: { value: new Color('#059669') },
    uScan: { value: 0 }, uRecovery: { value: 0 }, uLand: { value: land },
  }), [land])
  useEffect(() => () => land.dispose(), [land])
  useEffect(() => {
    const appearance = stateAppearance[state]
    const color = new Color(appearance.color), secondary = new Color(appearance.secondary)
    const ctx = gsap.context(() => {
      gsap.to(uniforms.uColor.value, { r: color.r, g: color.g, b: color.b, duration: .6 })
      gsap.to(uniforms.uSecondary.value, { r: secondary.r, g: secondary.g, b: secondary.b, duration: .6 })
      gsap.to(uniforms.uNoiseAmp, { value: appearance.noise, duration: .6 })
      gsap.to(uniforms.uScan, { value: ['PLANNING','READ_EXECUTION'].includes(state) ? 1 : 0, duration: .6 })
      gsap.to(uniforms.uRecovery, { value: state === 'RECONCILING' ? 1 : 0, duration: .35 })
      gsap.to(motion.current, { speed: appearance.speed, duration: .6 })
      if (state === 'RECONCILING') gsap.fromTo(motion.current, { glitch: 1 }, { glitch: 0, duration: .35 })
      if (state === 'VERIFIED' || state === 'FAILED') gsap.fromTo(motion.current, { pulse: 1 }, { pulse: 0, duration: 1.4, ease: 'power2.out' })
    })
    return () => ctx.revert()
  }, [state, uniforms])

  useFrame((_, frameDelta) => {
    onFrame(frameDelta)
    const dt = Math.min(frameDelta, .05)
    elapsed.current += dt
    phase.current += dt * motion.current.speed
    const t = elapsed.current
    uniforms.uTime.value = t
    const mic = sampleAudio()
    const simulated = state === 'LISTENING' ? .22 + .18*Math.sin(t*4)*Math.sin(t*2.3) : .018 + .008*Math.sin(t*.8)
    uniforms.uAudioLevel.value = MathUtils.damp(uniforms.uAudioLevel.value, mic ?? simulated, 9, dt)
    if (group.current) {
      group.current.rotation.x = MathUtils.damp(group.current.rotation.x, pointer.current.y*.14, 3, dt)
      group.current.rotation.y = MathUtils.damp(group.current.rotation.y, pointer.current.x*.14, 3, dt)
      group.current.position.x = Math.sin(t*75)*.017*motion.current.glitch
    }
    if (sphere.current) sphere.current.rotation.y += dt*motion.current.speed
    if (ringA.current && ringB.current) {
      ringA.current.rotation.z = MathUtils.damp(ringA.current.rotation.z, state === 'RECONCILING' ? 0 : phase.current*1.4, 5, dt)
      ringB.current.rotation.z = MathUtils.damp(ringB.current.rotation.z, state === 'RECONCILING' ? 0 : -phase.current*1.15, 5, dt)
      const expansion = 1+uniforms.uAudioLevel.value*.035
      ringA.current.scale.setScalar(expansion)
      ringB.current.scale.setScalar(expansion)
    }
    ringMaterial.current?.color.copy(uniforms.uColor.value)
    if (pulse.current && pulseMaterial.current) {
      pulse.current.scale.setScalar(1+(1-motion.current.pulse)*.65)
      pulseMaterial.current.opacity = motion.current.pulse*.55
      pulseMaterial.current.color.copy(uniforms.uColor.value)
    }
  })

  return <group ref={group} rotation={[.08, 0, -.12]}>
    <mesh ref={sphere} rotation={[0,-1.9,0]}>
      <icosahedronGeometry args={[1.35,48]} />
      <shaderMaterial vertexShader={globeVertex} fragmentShader={globeFragment} uniforms={uniforms} />
    </mesh>
    <mesh>
      <sphereGeometry args={[1.405,64,40]} />
      <shaderMaterial vertexShader={haloVertex} fragmentShader={haloFragment} uniforms={uniforms} side={BackSide} transparent depthWrite={false} blending={AdditiveBlending} />
    </mesh>
    <group rotation={[1.12,.2,-.3]}><group ref={ringA}>
      <mesh><torusGeometry args={[1.72,.003,6,192]} /><meshBasicMaterial ref={ringMaterial} color="#10F5A0" transparent opacity={.52} /></mesh>
      <mesh position={[1.72,0,0]}><sphereGeometry args={[.023,12,12]} /><meshBasicMaterial color="#caffed" toneMapped={false} /></mesh>
    </group></group>
    <group rotation={[.82,-.25,.4]}><group ref={ringB}>
      <mesh><torusGeometry args={[1.88,.002,6,192]} /><meshBasicMaterial color="#748a89" transparent opacity={.4} /></mesh>
      <mesh position={[-1.88,0,0]}><sphereGeometry args={[.016,12,12]} /><meshBasicMaterial color="#caffed" /></mesh>
    </group></group>
    <mesh ref={pulse} rotation={[0,0,.2]}><torusGeometry args={[1.5,.006,6,144]} /><meshBasicMaterial ref={pulseMaterial} transparent opacity={0} depthWrite={false} /></mesh>
  </group>
}

export default function VoiceGlobe3D(props: Props) {
  const reduced = useReducedMotion()
  const host = useRef<HTMLDivElement>(null)
  const pointer = useRef(new Vector2())
  const [visible, setVisible] = useState(!document.hidden)
  const [lost, setLost] = useState(false)
  const timings = useRef({ frames: 0, seconds: 0 })
  useEffect(() => {
    let inView = true
    const update = () => setVisible(inView && !document.hidden)
    const observer = new IntersectionObserver(([entry]) => { inView = entry.isIntersecting; update() }, { threshold: .05 })
    if (host.current) observer.observe(host.current)
    document.addEventListener('visibilitychange', update)
    return () => { observer.disconnect(); document.removeEventListener('visibilitychange', update) }
  }, [])
  const fallback = <EarthFallback state={props.state} />
  return <div ref={host} className="globe-canvas" role="img" aria-label={`Earth voice globe: ${stateAppearance[props.state].label}`} data-render-mode={reduced || lost ? 'svg' : visible ? 'webgl' : 'paused'}
    onPointerMove={e => { const box = e.currentTarget.getBoundingClientRect(); pointer.current.set((e.clientX-box.left)/box.width*2-1,(e.clientY-box.top)/box.height*2-1) }}
    onPointerLeave={() => pointer.current.set(0,0)}>
    {reduced || lost ? fallback : <WebGLBoundary fallback={fallback}>
      <Canvas dpr={[1,2]} camera={{ position: [0,0,5.6], fov: 43 }} frameloop={visible ? 'always' : 'never'} gl={{ alpha: true, antialias: true, powerPreference: 'low-power' }} fallback={fallback}>
        <ContextGuard onLost={() => setLost(true)} />
        <Earth {...props} pointer={pointer} onFrame={delta => {
          timings.current.frames++; timings.current.seconds += delta
          if (timings.current.frames >= 120) {
            if (host.current) host.current.dataset.frameRate = (timings.current.frames/timings.current.seconds).toFixed(1)
            timings.current = { frames: 0, seconds: 0 }
          }
        }} />
        <AdaptiveDpr pixelated />
        <EffectComposer multisampling={0}><Bloom luminanceThreshold={.7} intensity={.22} mipmapBlur /></EffectComposer>
      </Canvas>
    </WebGLBoundary>}
  </div>
}
