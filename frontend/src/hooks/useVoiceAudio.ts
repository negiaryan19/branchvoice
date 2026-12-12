import { useCallback, useEffect, useRef, useState } from 'react'

const MAX_RECORDING_MS = 60_000
const MIME_TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/ogg;codecs=opus', 'audio/webm']

interface TranscriptionResponse {
  raw_text: string
  clean_text: string
  action: string
  target: string | null
  command: string | null
  params: Record<string, string>
}

async function responseError(response: Response) {
  try {
    const body = await response.json()
    if (typeof body.detail === 'string') return body.detail
  } catch { /* use the safe fallback below */ }
  return 'Transcription failed. Please try again.'
}

export function useVoiceAudio(onTranscript: (text: string) => void) {
  const [listening, setListening] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const context = useRef<AudioContext | null>(null)
  const stream = useRef<MediaStream | null>(null)
  const recorder = useRef<MediaRecorder | null>(null)
  const analyser = useRef<AnalyserNode | null>(null)
  const bins = useRef<Uint8Array<ArrayBuffer> | null>(null)
  const chunks = useRef<Blob[]>([])
  const generation = useRef(0)
  const requesting = useRef(false)
  const discard = useRef(false)
  const stopTimer = useRef<number | null>(null)
  const transcriptHandler = useRef(onTranscript)

  useEffect(() => { transcriptHandler.current = onTranscript }, [onTranscript])

  const clearTimer = useCallback(() => {
    if (stopTimer.current !== null) window.clearTimeout(stopTimer.current)
    stopTimer.current = null
  }, [])

  const releaseInput = useCallback(() => {
    clearTimer()
    stream.current?.getTracks().forEach(track => track.stop())
    stream.current = null
    analyser.current?.disconnect()
    analyser.current = null
    bins.current = null
    void context.current?.close().catch(() => {})
    context.current = null
  }, [clearTimer])

  const cancel = useCallback(() => {
    generation.current += 1
    discard.current = true
    clearTimer()
    const active = recorder.current
    recorder.current = null
    if (active && active.state !== 'inactive') active.stop()
    chunks.current = []
    releaseInput()
    setListening(false)
    setTranscribing(false)
    setPending(false)
  }, [clearTimer, releaseInput])

  const finish = useCallback(() => {
    const active = recorder.current
    if (active?.state === 'recording') {
      clearTimer()
      active.stop()
    }
  }, [clearTimer])

  const start = useCallback(async () => {
    if (requesting.current || recorder.current || transcribing) return
    requesting.current = true
    discard.current = false
    setPending(true)
    setError('')
    const request = ++generation.current
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
        throw new Error('Voice recording requires a current browser on localhost or HTTPS.')
      }
      const input = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
        video: false,
      })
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

      const mimeType = MIME_TYPES.find(type => MediaRecorder.isTypeSupported(type))
      const active = new MediaRecorder(input, mimeType ? { mimeType } : undefined)
      recorder.current = active
      chunks.current = []
      active.addEventListener('dataavailable', event => {
        if (event.data.size) chunks.current.push(event.data)
      })
      active.addEventListener('stop', () => {
        const recorded = new Blob(chunks.current, { type: active.mimeType || mimeType || 'audio/webm' })
        recorder.current = null
        chunks.current = []
        releaseInput()
        setListening(false)
        if (discard.current || request !== generation.current) return
        if (!recorded.size) {
          setError('The recording was empty. Please try again.')
          return
        }
        setTranscribing(true)
        void fetch('/api/v1/voice/transcribe', {
          method: 'POST',
          headers: { 'Content-Type': recorded.type },
          body: recorded,
        }).then(async response => {
          if (!response.ok) throw new Error(await responseError(response))
          return response.json() as Promise<TranscriptionResponse>
        }).then(result => {
          if (request === generation.current) transcriptHandler.current(result.clean_text)
        }).catch(reason => {
          if (request === generation.current) {
            setError(reason instanceof Error ? reason.message : 'Transcription failed. Please try again.')
          }
        }).finally(() => {
          if (request === generation.current) setTranscribing(false)
        })
      }, { once: true })
      input.getAudioTracks().forEach(track => track.addEventListener('ended', finish, { once: true }))
      active.start(250)
      setListening(true)
      stopTimer.current = window.setTimeout(() => {
        if (active.state === 'recording') active.stop()
      }, MAX_RECORDING_MS)
    } catch (reason) {
      if (request === generation.current) {
        releaseInput()
        recorder.current = null
        setError(reason instanceof DOMException && reason.name === 'NotAllowedError'
          ? 'Microphone access was declined. Allow it in your browser settings and try again.'
          : reason instanceof Error ? reason.message : 'Microphone unavailable.')
      }
    } finally {
      requesting.current = false
      setPending(false)
    }
  }, [finish, releaseInput, transcribing])

  const sample = useCallback(() => {
    if (!analyser.current || !bins.current) return null
    analyser.current.getByteFrequencyData(bins.current)
    let energy = 0
    for (let i = 2; i < 48; i++) energy += bins.current[i] / 255
    return Math.min(1, energy / 46 * 1.8)
  }, [])

  useEffect(() => {
    const hide = () => { if (document.hidden) cancel() }
    document.addEventListener('visibilitychange', hide)
    return () => { document.removeEventListener('visibilitychange', hide); cancel() }
  }, [cancel])

  return { listening, transcribing, pending, error, start, finish, cancel, sample }
}
