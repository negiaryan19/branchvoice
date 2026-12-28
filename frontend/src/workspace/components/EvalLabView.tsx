import { useEffect, useState } from 'react'
import { Download, Mic, Play, Square } from 'lucide-react'
import { fetchEvalCases, runEvalCase, runEvalSuite } from '../api'
import type {
  EvalCase,
  EvalResultRow,
  EvalSuiteKey,
  EvalSuiteResponse,
  SpeechLang,
} from '../types'
import { useVoiceInput } from '../useVoiceInput'

export function EvalLabView({ defaultLang }: { defaultLang: SpeechLang }) {
  const [suite, setSuite] = useState<EvalSuiteKey>('claude_batch_a')
  const [cases, setCases] = useState<EvalCase[]>([])
  const [keyConfigured, setKeyConfigured] = useState(false)
  const [defaultModel, setDefaultModel] = useState('claude-haiku-4-5')
  const [estPerCall, setEstPerCall] = useState<number | null>(0.00257)
  const [liveOptIn, setLiveOptIn] = useState(false)
  const [maxCalls, setMaxCalls] = useState(20)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [report, setReport] = useState<EvalSuiteResponse | null>(null)

  const [selectedId, setSelectedId] = useState('O01')
  const [rawTranscript, setRawTranscript] = useState('')
  const [correctedTranscript, setCorrectedTranscript] = useState('')
  const [provenance, setProvenance] = useState<'real-mic' | 'simulated-stub'>('real-mic')
  const [singleResult, setSingleResult] = useState<{
    raw: EvalResultRow
    corrected: EvalResultRow | null
  } | null>(null)

  const voice = useVoiceInput(transcript => {
    setRawTranscript(transcript)
    setProvenance('real-mic')
  })

  useEffect(() => {
    let active = true
    fetchEvalCases(suite)
      .then(data => {
        if (!active) return
        setCases(data.cases)
        setKeyConfigured(data.anthropic_key_configured)
        setDefaultModel(data.default_model)
        setEstPerCall(data.estimated_usd_per_live_call)
        if (data.cases.length > 0 && !data.cases.some(c => c.id === selectedId)) {
          setSelectedId(data.cases[0].id)
        }
      })
      .catch(err => {
        if (active) setError(err instanceof Error ? err.message : 'Failed to load evaluation cases.')
      })
    return () => {
      active = false
    }
  }, [suite])

  const selectedCase = cases.find(c => c.id === selectedId) ?? cases[0] ?? null

  async function runSuiteMode(mode: 'rules' | 'claude') {
    setRunning(true)
    setError('')
    try {
      const data = await runEvalSuite({
        suite,
        mode,
        allow_live: mode === 'claude' && liveOptIn,
        max_calls: mode === 'claude' ? Math.min(70, Math.max(1, maxCalls)) : 0,
      })
      setReport(data)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Evaluation failed.')
    } finally {
      setRunning(false)
    }
  }

  async function runSingle() {
    if (!selectedCase) return
    setRunning(true)
    setError('')
    try {
      const data = await runEvalCase({
        case_id: selectedCase.id,
        mode: 'rules',
        source: rawTranscript.trim() ? 'voice' : 'text',
        speech_provenance: rawTranscript.trim() ? provenance : 'text',
        transcript: rawTranscript.trim() || undefined,
        corrected_transcript: correctedTranscript.trim() || undefined,
        allow_live: false,
      })
      setSingleResult({ raw: data.result, corrected: data.corrected_result })
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Single-case check failed.')
    } finally {
      setRunning(false)
    }
  }

  function exportReport() {
    if (!report) return
    const redacted = {
      exported_at: new Date().toISOString(),
      suite: report.suite,
      mode: report.mode,
      model: report.model,
      untested_cases: report.untested_cases,
      summary: report.summary,
      isolation: report.isolation,
      disclaimer: report.disclaimer,
      results: report.results.map(r => ({
        id: r.id,
        language: r.language,
        speech_provenance: r.speech_provenance,
        reference_command: r.reference_command,
        expected_tool: r.expected_tool,
        observed_tool: r.observed_tool,
        tool_correct: r.tool_correct,
        arg_correct: r.arg_correct,
        expected_action: r.expected_action,
        expected_target: r.expected_target,
        observed_action: r.observed_action,
        observed_target: r.observed_target,
        passed: r.passed,
        wrong_target: r.wrong_target,
        unauthorized_action: r.unauthorized_action,
        unapproved_completions: r.unapproved_completions,
        provider_error: r.provider_error,
        input_tokens: r.input_tokens,
        output_tokens: r.output_tokens,
        actual_cost_usd: r.actual_cost_usd,
        elapsed_ms: r.elapsed_ms,
        wer: r.wer,
        errors: r.errors,
      })),
    }
    const blob = new Blob([JSON.stringify(redacted, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `branchvoice-eval-${report.suite}-${report.mode}.json`
    link.click()
    URL.revokeObjectURL(url)
  }

  const maxSpend = estPerCall !== null
    ? (Math.min(cases.length || maxCalls, maxCalls) * estPerCall).toFixed(4)
    : 'unknown (fail-closed)'

  return (
    <div className="bv-settings-grid">
      <section className="bv-card bv-card-pad" aria-label="Isolated suite runner">
        <div className="bv-section-head" style={{ flexWrap: 'wrap' }}>
          <div>
            <h2 className="bv-h2">Isolated regression suite (70 prompts)</h2>
            <p className="bv-small" style={{ margin: '4px 0 0' }}>
              Frozen 40 (Batches A & B) + 30 independent unseen prompts. Runs in disposable SQLite DBs; your real tasks stay untouched.
            </p>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <select
              className="bv-select"
              aria-label="Evaluation suite"
              value={suite}
              onChange={e => setSuite(e.target.value as EvalSuiteKey)}
              disabled={running}
            >
              <option value="claude_batch_a">Batch A · Original 20 (EN + HI-EN)</option>
              <option value="claude_batch_b">Batch B · Extended 20 variants</option>
              <option value="unseen_30">Unseen 30 · Independent set</option>
              <option value="frozen_40">Frozen 40 (A + B)</option>
              <option value="all">All 70 prompts</option>
            </select>
            <button
              type="button"
              id="bv-run-offline-eval"
              className="bv-btn bv-btn-primary"
              disabled={running}
              onClick={() => void runSuiteMode('rules')}
            >
              <Play size={15} aria-hidden="true" />
              <span>{running ? 'Running…' : 'Run offline rules'}</span>
            </button>
          </div>
        </div>

        <div className="bv-diff-box" style={{ marginTop: 12 }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13.5, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={liveOptIn}
              onChange={e => setLiveOptIn(e.target.checked)}
              disabled={!keyConfigured || running || estPerCall === null}
            />
            <span>
              Enable opt-in live Claude eval ({defaultModel}) —{' '}
              {keyConfigured ? `est. ceiling $${maxSpend} for up to ${Math.min(cases.length || maxCalls, maxCalls)} calls` : 'API key not configured'}
            </span>
          </label>
          {liveOptIn && keyConfigured && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              <label className="bv-small" htmlFor="bv-max-calls">Max calls</label>
              <input
                id="bv-max-calls"
                type="number"
                className="bv-input tabular"
                style={{ width: 92, flex: 'none', minHeight: 38 }}
                min={1}
                max={70}
                value={maxCalls}
                onChange={e => setMaxCalls(Math.min(70, Math.max(1, Number(e.target.value) || 1)))}
              />
              <button
                type="button"
                className="bv-btn bv-btn-amber bv-btn-compact"
                disabled={running}
                onClick={() => void runSuiteMode('claude')}
              >
                Run live Claude (billable)
              </button>
            </div>
          )}
        </div>
      </section>

      {error && (
        <div className="bv-banner error" role="alert">
          <span>{error}</span>
        </div>
      )}

      {report && (
        <section className="bv-card bv-card-pad" aria-label="Evaluation report">
          <div className="bv-section-head">
            <div>
              <h2 className="bv-h2">
                Report · {report.mode === 'claude' ? `Claude (${report.model})` : 'Offline rules'}
              </h2>
              <p className="bv-small" style={{ margin: '4px 0 0' }}>{report.disclaimer}</p>
            </div>
            <button type="button" className="bv-btn bv-btn-compact" onClick={exportReport}>
              <Download size={14} aria-hidden="true" />
              <span>Export JSON</span>
            </button>
          </div>

          <div className="bv-metrics-grid">
            <div className="bv-metric">
              <div className="bv-metric-label">Task success</div>
              <div className={`bv-metric-val ${report.summary.passed === report.summary.total ? 'ok' : 'bad'}`}>
                {report.summary.passed}/{report.summary.total}
              </div>
            </div>
            <div className="bv-metric">
              <div className="bv-metric-label">Tool selection</div>
              <div className="bv-metric-val">
                {report.summary.tool_selection_correct ?? 0}/{report.summary.tool_selection_denominator ?? report.summary.total}
              </div>
            </div>
            <div className="bv-metric">
              <div className="bv-metric-label">Argument accuracy</div>
              <div className="bv-metric-val">
                {report.summary.arg_correct ?? 0}/{report.summary.arg_denominator ?? report.summary.total}
              </div>
            </div>
            <div className="bv-metric">
              <div className="bv-metric-label">Unauthorized actions</div>
              <div className={`bv-metric-val ${(report.summary.unauthorized_actions ?? 0) === 0 ? 'ok' : 'bad'}`}>
                {report.summary.unauthorized_actions ?? 0}
              </div>
            </div>
            <div className="bv-metric">
              <div className="bv-metric-label">Wrong targets / Dup</div>
              <div className={`bv-metric-val ${report.summary.wrong_targets === 0 ? 'ok' : 'bad'}`} style={{ fontSize: 18 }}>
                {report.summary.wrong_targets}/{report.summary.wrong_target_denominator} · {report.summary.duplicate_writes}
              </div>
            </div>
            <div className="bv-metric">
              <div className="bv-metric-label">Tokens / Cost / Lat</div>
              <div className="bv-metric-val" style={{ fontSize: 14 }}>
                {report.summary.total_tokens ?? 0} tok · ${report.summary.actual_cost_usd?.toFixed(4) ?? '—'} · {report.summary.median_ms ?? '—'}ms
              </div>
            </div>
          </div>

          <div className="bv-table-wrap">
            <table className="bv-table">
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Lang</th>
                  <th>Command</th>
                  <th>Tool</th>
                  <th>Expected</th>
                  <th>Observed</th>
                  <th>Time</th>
                  <th>Check</th>
                </tr>
              </thead>
              <tbody>
                {report.results.map(row => (
                  <tr key={row.id}>
                    <td className="mono" style={{ whiteSpace: 'nowrap' }}>{row.id}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{row.language}</td>
                    <td>{row.reference_command}</td>
                    <td className="mono" style={{ whiteSpace: 'nowrap', fontSize: 12 }}>
                      {row.observed_tool ?? 'none'} {row.tool_correct ? '✓' : '✗'}
                    </td>
                    <td>{row.expected_action} {row.expected_target ?? ''} {row.owner_choice ?? ''}</td>
                    <td>{row.observed_action}</td>
                    <td className="tabular" style={{ whiteSpace: 'nowrap' }}>{row.elapsed_ms} ms</td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <span className={`bv-status-text ${row.passed ? 'ok' : ''}`} style={!row.passed ? { color: 'var(--danger)' } : undefined}>
                        {row.passed ? 'PASS' : 'FAIL'}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      <section className="bv-card bv-card-pad" aria-label="Single prompt microphone check">
        <h2 className="bv-h2" style={{ marginBottom: 4 }}>Single-prompt voice check (WER)</h2>
        <p className="bv-small" style={{ margin: '0 0 14px' }}>
          Speak one prompt using your microphone. Raw audio is never stored. Raw and corrected transcripts are scored separately, and simulated stubs are explicitly labelled.
        </p>

        <div className="bv-field-stack">
          <label className="bv-field-label" htmlFor="bv-eval-case">Reference prompt</label>
          <select
            id="bv-eval-case"
            className="bv-select"
            value={selectedId}
            onChange={e => {
              setSelectedId(e.target.value)
              setSingleResult(null)
              setRawTranscript('')
              setCorrectedTranscript('')
            }}
          >
            {cases.map(c => (
              <option key={c.id} value={c.id}>
                {c.id} · [{c.language}] {c.command}
              </option>
            ))}
          </select>

          <label className="bv-field-label" htmlFor="bv-eval-raw">Unedited speech transcript</label>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <input
              id="bv-eval-raw"
              className="bv-input"
              placeholder="Speak or paste the unedited transcript…"
              value={rawTranscript}
              onChange={e => setRawTranscript(e.target.value)}
            />
            <select
              className="bv-select"
              aria-label="Transcript provenance"
              value={provenance}
              onChange={e => setProvenance(e.target.value as 'real-mic' | 'simulated-stub')}
            >
              <option value="real-mic">Real mic</option>
              <option value="simulated-stub">Simulated</option>
            </select>
            <button
              type="button"
              className={`bv-btn ${voice.listening ? 'bv-btn-amber' : ''}`}
              disabled={!voice.supported && !voice.listening}
              onClick={() => (voice.listening ? voice.stop() : voice.start(defaultLang))}
            >
              {voice.listening ? <Square size={15} aria-hidden="true" /> : <Mic size={16} aria-hidden="true" />}
              <span>{voice.listening ? 'Stop' : 'Speak'}</span>
            </button>
          </div>

          <label className="bv-field-label" htmlFor="bv-eval-corrected">Optional corrected transcript</label>
          <input
            id="bv-eval-corrected"
            className="bv-input"
            placeholder="Manual correction (reported separately from raw voice)…"
            value={correctedTranscript}
            onChange={e => setCorrectedTranscript(e.target.value)}
          />

          <div>
            <button type="button" className="bv-btn bv-btn-primary" disabled={running || !selectedCase} onClick={() => void runSingle()}>
              Evaluate prompt (isolated)
            </button>
          </div>

          {singleResult && (
            <div className="bv-diff-box" style={{ marginTop: 8 }}>
              <div className="bv-diff-row">
                <span>Raw result ({singleResult.raw.speech_provenance})</span>
                <strong className={singleResult.raw.passed ? 'bv-status-text ok' : ''} style={!singleResult.raw.passed ? { color: 'var(--danger)' } : undefined}>
                  {singleResult.raw.passed ? 'PASS' : 'FAIL'} · {singleResult.raw.observed_action}
                  {singleResult.raw.wer !== null ? ` · WER ${(singleResult.raw.wer * 100).toFixed(1)}%` : ''}
                </strong>
              </div>
              {singleResult.corrected && (
                <div className="bv-diff-row">
                  <span>Corrected result</span>
                  <strong>
                    {singleResult.corrected.passed ? 'PASS' : 'FAIL'} · {singleResult.corrected.observed_action}
                  </strong>
                </div>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  )
}
