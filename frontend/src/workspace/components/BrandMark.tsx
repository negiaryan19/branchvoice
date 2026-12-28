export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 36 36"
      fill="none"
      aria-hidden="true"
      className="bv-mark"
    >
      <rect width="36" height="36" rx="10" fill="var(--accent)" />
      <path
        d="M8.5 16v4M13 12v12M17.5 8.5v19M21.5 18h2.5l3.5-5.5M24 18l3.5 5.5"
        stroke="var(--accent-ink)"
        strokeWidth="2.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}
