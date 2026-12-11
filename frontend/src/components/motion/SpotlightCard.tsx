import { useRef, type HTMLAttributes } from 'react'

export function SpotlightCard({ children, className = '', ...props }: HTMLAttributes<HTMLDivElement>) {
  const ref = useRef<HTMLDivElement>(null)
  return <div {...props} ref={ref} className={`spotlight-card ${className}`} onPointerMove={event => {
    const rect = event.currentTarget.getBoundingClientRect()
    ref.current?.style.setProperty('--pointer-x', `${event.clientX - rect.left}px`)
    ref.current?.style.setProperty('--pointer-y', `${event.clientY - rect.top}px`)
  }}>{children}</div>
}
