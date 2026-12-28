import type { KeyboardEvent, RefObject } from 'react'
import { CornerDownLeft, Mic, Square, X } from 'lucide-react'
import { Waveform } from './Waveform'
import type { ComposerPhase, InputSource, SpeechLang } from '../types'
import type { VoiceInputState } from '../useVoiceInput'

const PHASE_TEXT: Record<ComposerPhase, string> = {
  idle: 'Ready',
  listening: 'Listening',
  transcribing: 'Transcribing',
  review: 'Review transcript before running',
  running: 'Running command…',
  awaiting_approval: 'Awaiting your approval',
  verified: 'Verified receipt recorded',
  failed: 'Command did not execute',
}

interface ComposerProps {
  text: string
  source: InputSource
  lang: SpeechLang
  phase: ComposerPhase
  busy: boolean
  disabled: boolean
  voice: VoiceInputState
  isEmpty: boolean
  textareaRef: RefObject<HTMLTextAreaElement | null>
  onTextChange: (value: string) => void
  onLangChange: (lang: SpeechLang) => void
  onSubmit: () => void
  onCancel: () => void
  onExample: (example: string) => void
}

export function Composer({
  text,
  source,
  lang,
  phase,
  busy,
  disabled,
  voice,
  isEmpty,
  textareaRef,
  onTextChange,
  onLangChange,
  onSubmit,
  onCancel,
  onExample,
}: ComposerProps) {
  const showWaveform = voice.listening || voice.transcribing
  const canSubmit = Boolean(text.trim()) && !busy && !disabled && !voice.listening && !voice.transcribing
  const showCancel = voice.listening || voice.transcribing || phase === 'review' || Boolean(text.trim())

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return
    if (e.key === 'Escape') {
      e.preventDefault()
      onCancel()
      return
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      if (canSubmit) onSubmit()
    }
  }

  return (
    <form
      className={`bv-composer ${phase}`}
      onSubmit={e => {
        e.preventDefault()
        if (canSubmit) onSubmit()
      }}
      aria-label="Command composer"
    >
      <div className="bv-composer-top">
        <span className={`bv-state-label ${phase}`} id="bv-composer-state">
          <span className="dot" aria-hidden="true" />
          <span>{PHASE_TEXT[phase]}</span>
        </span>
        {source === 'voice' && text.trim() && (
          <span className="bv-small">Voice transcript · editable</span>
        )}
      </div>

      <Waveform
        active={showWaveform}
        hasLiveLevels={voice.hasLiveLevels}
        levels={voice.levels}
        label={voice.transcribing ? 'Finalizing transcript' : 'Listening'}
      />

      <textarea
        ref={textareaRef}
        id="bv-command-input"
        className="bv-textarea"
        rows={2}
        maxLength={500}
        disabled={busy || disabled || voice.listening}
        value={text}
        onChange={e => onTextChange(e.target.value)}
        onKeyDown={handleKeyDown}
        aria-label="Task command"
        placeholder="Add task Buy milk  ·  Mere tasks dikhao  ·  Task 1 complete karo"
      />

      <div className="bv-composer-bar">
        <div className="bv-composer-controls">
          <select
            id="bv-language"
            className="bv-select"
            aria-label="Speech language"
            value={lang}
            disabled={busy || voice.listening}
            onChange={e => onLangChange(e.target.value as SpeechLang)}
          >
            <option value="en-IN">EN · India</option>
            <option value="hi-IN">हिन्दी</option>
          </select>

          <button
            type="button"
            id="bv-mic-btn"
            className={`bv-btn ${voice.listening ? 'bv-btn-amber' : ''}`}
            disabled={busy || disabled || (!voice.supported && !voice.listening)}
            aria-pressed={voice.listening}
            onClick={() => {
              if (voice.listening) voice.stop()
              else voice.start(lang)
            }}
          >
            {voice.listening ? (
              <>
                <Square size={15} aria-hidden="true" />
                <span>Stop</span>
              </>
            ) : (
              <>
                <Mic size={16} aria-hidden="true" />
                <span>Speak</span>
              </>
            )}
          </button>

          {showCancel && (
            <button
              type="button"
              id="bv-cancel-input"
              className="bv-btn bv-btn-ghost"
              disabled={busy}
              onClick={onCancel}
            >
              <X size={16} aria-hidden="true" />
              <span>Cancel</span>
            </button>
          )}
        </div>

        <button
          type="submit"
          id="bv-run-btn"
          className="bv-btn bv-btn-primary bv-composer-run"
          disabled={!canSubmit}
        >
          <span>{busy ? 'Running…' : 'Run'}</span>
          {!busy && <CornerDownLeft size={15} aria-hidden="true" />}
        </button>
      </div>

      {isEmpty && !text.trim() && !voice.listening && (
        <div className="bv-chips" style={{ marginTop: 12 }}>
          <button type="button" className="bv-chip" onClick={() => onExample('Add task Buy milk')}>
            Try: Add task Buy milk
          </button>
          <button type="button" className="bv-chip" onClick={() => onExample('Mere tasks dikhao')}>
            Mere tasks dikhao
          </button>
        </div>
      )}

      <p className="bv-composer-note">
        {voice.supported
          ? 'Browser controls speech recognition and may send audio to its speech provider. Speech never runs automatically.'
          : 'Speech recognition is unavailable in this browser. Type your command or use keyboard dictation.'}
        {' '}Enter runs · Shift+Enter newline · Esc cancels.
      </p>

      {voice.error && (
        <div className="bv-banner error" role="alert" style={{ marginTop: 10 }}>
          <span>{voice.error}</span>
          <button type="button" className="bv-btn bv-btn-compact" onClick={voice.clearError}>
            Dismiss
          </button>
        </div>
      )}
    </form>
  )
}
