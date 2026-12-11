import { useCallback, useEffect, useRef, useState } from 'react'

// Local amplitude only. No recording, persistence, transcription or transmission.
export function useVoiceAudio() {
  const [listening, setListening] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const context = useRef<AudioContext | null>(null)
  const stream = useRef<MediaStream | null>(null)
  const analyser = useRef<AnalyserNode | null>(null)
  const bins = useRef<Uint8Array<ArrayBuffer> | null>(null)
  const generation = useRef(0)
  const requesting = useRef(false)

  const release = useCallback(() => {
    generation.current += 1
    stream.current?.getTracks().forEach(track => track.stop())
    stream.current = null
    analyser.current?.disconnect()
    analyser.current = null
    bins.current = null
    void context.current?.close().catch(() => {})
    context.current = null
  }, [])

  const stop = useCallback(() => {
    release()
    setListening(false)
  }, [release])

  const start = useCallback(async () => {
    if (requesting.current || stream.current) return
    requesting.current = true
    setPending(true)
    setError('')
    const request = ++generation.current
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Microphone capture requires localhost or HTTPS.')
      const input = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true }, video: false })
      if (request !== generation.current) {
        input.getTracks().forEach(track => track.stop())
        return
      }
      stream.current = input
      const audio = new AudioContext()
      context.current = audio
      await audio.resume()
      if (request !== generation.current) return
      const meter = audio.createAnalyser()
      meter.fftSize = 512
      meter.smoothingTimeConstant = .82
      audio.createMediaStreamSource(input).connect(meter)
      analyser.current = meter
      bins.current = new Uint8Array(meter.frequencyBinCount)
      input.getAudioTracks().forEach(track => track.addEventListener('ended', stop, { once: true }))
      setListening(true)
    } catch (reason) {
      if (request === generation.current) {
        release()
        setError(reason instanceof DOMException && reason.name === 'NotAllowedError'
          ? 'Microphone access was declined. You can still use the visual simulator.'
          : reason instanceof Error ? reason.message : 'Microphone unavailable.')
      }
    } finally {
      requesting.current = false
      setPending(false)
    }
  }, [release, stop])

  const sample = useCallback(() => {
    if (!analyser.current || !bins.current) return null
    analyser.current.getByteFrequencyData(bins.current)
    let energy = 0
    for (let i = 2; i < 48; i++) energy += bins.current[i] / 255
    return Math.min(1, energy / 46 * 1.8)
  }, [])

  useEffect(() => {
    const hide = () => { if (document.hidden) stop() }
    document.addEventListener('visibilitychange', hide)
    return () => { document.removeEventListener('visibilitychange', hide); release() }
  }, [release, stop])
  return { listening, pending, error, start, stop, sample }
}
