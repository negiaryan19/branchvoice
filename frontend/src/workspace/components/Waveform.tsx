export function Waveform({
  active,
  hasLiveLevels,
  levels,
  label,
}: {
  active: boolean
  hasLiveLevels: boolean
  levels: number[]
  label: string
}) {
  if (!active) return null
  if (hasLiveLevels) {
    return (
      <div className="bv-wave" role="status" aria-live="polite" aria-label={label}>
        <div className="bv-wave-bars" aria-hidden="true">
          {levels.map((level, idx) => (
            <span
              key={idx}
              style={{ transform: `scaleY(${Math.max(0.16, level).toFixed(3)})` }}
            />
          ))}
        </div>
        <span className="bv-wave-label">{label} · live mic level</span>
      </div>
    )
  }
  return (
    <div className="bv-wave bv-wave-fallback" role="status" aria-live="polite">
      <span className="bv-listening-dot" aria-hidden="true" />
      <span className="bv-wave-label">{label} · browser speech (no raw audio meter)</span>
    </div>
  )
}
