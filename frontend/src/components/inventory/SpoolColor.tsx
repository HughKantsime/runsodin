export function colorCode(value?: string | null) {
  const rgb = value?.trim().replace(/^#/, '')
  return rgb && /^[a-f0-9]{6}$/i.test(rgb) ? '#' + rgb.toUpperCase() : null
}

export default function SpoolColor({ label, hex }: { label?: string | null; hex?: string | null }) {
  const code = colorCode(hex)
  return <span className="inline-flex flex-wrap items-center gap-1 [overflow-wrap:anywhere]">
    {code && <span aria-hidden="true" className="size-4 shrink-0 rounded-full border border-current" style={{ backgroundColor: code }} />}
    {label && (!code || colorCode(label) !== code) && <span>{label}</span>}
    {code && <span className="font-mono text-xs">{code}</span>}
  </span>
}
