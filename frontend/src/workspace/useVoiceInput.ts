import { useCallback, useEffect, useRef, useState } from 'react'
import type { SpeechLang } from './types'

interface SpeechRecognitionAlternativeLike {
  transcript: string
}

interface SpeechRecognitionResultLike {
  isFinal?: boolean
  0: SpeechRecognitionAlternativeLike
}

interface SpeechRecognitionEventLike {
  results: ArrayLike<SpeechRecognitionResultLike>
}

interface SpeechRecognitionLike {
  lang: string
  interimResults: boolean
  continuous?: boolean
  onresult: ((event: SpeechRecognitionEventLike) => void) | null
  onerror: ((event: { error?: string }) => void) | null
  onend: (() => void) | null
  start(): void
  stop(): void
  abort?: () => void
}

type SpeechCtor = new () => SpeechRecognitionLike

function getSpeechCtor(): SpeechCtor | null {
  const win = window as unknown as {
    SpeechRecognition?: SpeechCtor
    webkitSpeechRecognition?: SpeechCtor
  }
  return win.SpeechRecognition || win.webkitSpeechRecognition || null
}

const ZERO_LEVELS = new Array<number>(16).fill(0)

export interface VoiceInputState {
  supported: boolean
  listening: boolean
  transcribing: boolean
  hasLiveLevels: boolean
  levels: number[]
  error: string
  start: (lang: SpeechLang) => void
  stop: () => void
  cancel: () => void
  clearError: () => void
}

export function useVoiceInput(onTranscript: (text: string) => void): VoiceInputState {
  const [supported] = useState(() => typeof window !== 'undefined' && Boolean(getSpeechCtor()))
  const [listening, setListening] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [hasLiveLevels, setHasLiveLevels] = useState(false)
  const [levels, setLevels] = useState<number[]>(ZERO_LEVELS)
  const [error, setError] = useState('')

  const recognitionRef = useRef<SpeechRecognitionLike | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const audioCtxRef = useRef<AudioContext | null>(null)
  const rafRef = useRef<number | null>(null)
  const cancelledRef = useRef(false)
  const gotResultRef = useRef(false)
  const callbackRef = useRef(onTranscript)
  callbackRef.current = onTranscript

  const teardownAudio = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current)
      rafRef.current = null
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach(track => track.stop())
      streamRef.current = null
    }
    if (audioCtxRef.current) {
      void audioCtxRef.current.close().catch(() => {})
      audioCtxRef.current = null
    }
    setHasLiveLevels(false)
    setLevels(ZERO_LEVELS)
  }, [])

  const startMeter = useCallback(async () => {
    if (!navigator.mediaDevices?.getUserMedia || typeof AudioContext === 'undefined') {
      return
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      if (cancelledRef.current || !recognitionRef.current) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      const ctx = new AudioContext()
      const source = ctx.createMediaStreamSource(stream)
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 64
      analyser.smoothingTimeConstant = 0.72
      source.connect(analyser)

      streamRef.current = stream
      audioCtxRef.current = ctx
      setHasLiveLevels(true)

      const bins = new Uint8Array(analyser.frequencyBinCount)
      const tick = () => {
        analyser.getByteFrequencyData(bins)
        const next: number[] = []
        for (let i = 0; i < 16; i += 1) {
          const val = bins[Math.min(bins.length - 1, i)] ?? 0
          next.push(Math.max(0.08, Math.min(1, val / 220)))
        }
        setLevels(next)
        rafRef.current = requestAnimationFrame(tick)
      }
      rafRef.current = requestAnimationFrame(tick)
    } catch {
      // SpeechRecognition can still operate without raw AudioContext levels.
      // Leave hasLiveLevels=false so UI shows an honest listening indicator instead of fake bars.
      setHasLiveLevels(false)
    }
  }, [])

  const start = useCallback((lang: SpeechLang) => {
    const Ctor = getSpeechCtor()
    if (!Ctor) {
      setError('Speech recognition is unavailable in this browser. Type or use keyboard dictation.')
      return
    }
    cancelledRef.current = false
    gotResultRef.current = false
    setError('')
    setTranscribing(false)
    try {
      const recognition = new Ctor()
      recognition.lang = lang
      recognition.interimResults = false
      recognition.continuous = false
      recognition.onresult = event => {
        if (cancelledRef.current) return
        const raw = event.results?.[0]?.[0]?.transcript ?? ''
        const cleaned = raw.trim()
        if (cleaned) {
          gotResultRef.current = true
          callbackRef.current(cleaned)
        }
      }
      recognition.onerror = event => {
        if (cancelledRef.current) return
        const code = event?.error
        if (code === 'not-allowed' || code === 'service-not-allowed') {
          setError('Microphone permission denied. Enable mic access in your browser or type your command.')
        } else if (code === 'no-speech') {
          setError('No speech detected. Try again closer to the mic or type your command.')
        } else if (code !== 'aborted') {
          setError('Speech recognition stopped unexpectedly. Check microphone access or type your command.')
        }
      }
      recognition.onend = () => {
        recognitionRef.current = null
        teardownAudio()
        setListening(false)
        setTranscribing(false)
      }
      recognitionRef.current = recognition
      setListening(true)
      recognition.start()
      void startMeter()
    } catch {
      recognitionRef.current = null
      teardownAudio()
      setListening(false)
      setTranscribing(false)
      setError('Could not start speech recognition. Type your command instead.')
    }
  }, [startMeter, teardownAudio])

  const stop = useCallback(() => {
    if (!recognitionRef.current) return
    setTranscribing(!gotResultRef.current)
    teardownAudio()
    try {
      recognitionRef.current.stop()
    } catch {
      setListening(false)
      setTranscribing(false)
    }
  }, [teardownAudio])

  const cancel = useCallback(() => {
    cancelledRef.current = true
    teardownAudio()
    const current = recognitionRef.current
    recognitionRef.current = null
    if (current) {
      try {
        if (typeof current.abort === 'function') current.abort()
        else current.stop()
      } catch {
        // ignore abort errors
      }
    }
    setListening(false)
    setTranscribing(false)
  }, [teardownAudio])

  const clearError = useCallback(() => setError(''), [])

  useEffect(() => () => {
    cancelledRef.current = true
    teardownAudio()
    const current = recognitionRef.current
    if (current) {
      try {
        if (typeof current.abort === 'function') current.abort()
        else current.stop()
      } catch {
        // ignore unmount abort errors
      }
    }
  }, [teardownAudio])

  return { supported, listening, transcribing, hasLiveLevels, levels, error, start, stop, cancel, clearError }
}
