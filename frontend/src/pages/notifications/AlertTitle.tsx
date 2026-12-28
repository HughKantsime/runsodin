import { useEffect, useState } from 'react'

/** Titles longer than this are shown on two lines until tapped. */
export const LONG_ALERT_TITLE = 80

/**
 * A single alert's title. Short titles render exactly as before; a long one (a full job name)
 * is clamped to two lines and expands in place when pressed, so nothing is lost.
 */
export default function AlertTitle({ title, rejecting }: { title: string; rejecting?: boolean }) {
  const [open, setOpen] = useState(false)
  useEffect(() => { if (rejecting) setOpen(true) }, [rejecting])
  const style = { color: 'var(--brand-text-primary)' }
  if ((title || '').length <= LONG_ALERT_TITLE) {
    return <div className="text-sm font-semibold" style={style}>{title}</div>
  }
  return (
    <button
      type="button"
      aria-expanded={open}
      title={title}
      onClick={() => setOpen(value => !value)}
      className="block w-full text-left text-sm font-semibold"
      style={style}
    >
      {/* The clamp sits on a span: a button cannot be the clamped box itself. */}
      <span data-alert-title className={`break-words ${open ? 'block' : 'line-clamp-2'}`}>{title}</span>
    </button>
  )
}
