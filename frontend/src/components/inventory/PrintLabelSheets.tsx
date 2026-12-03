import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { canDo } from '../../permissions'
import { Link } from 'react-router-dom'
import { labelDesigns, renderLabelPage, renderUrl } from '../../api/labelDesigns'

export default function PrintLabelSheets({ ids, audience, orgId = null }: { ids: number[]; audience: string; orgId?: number | null }) {
  const { data, error } = useQuery({ queryKey: ['label-designs', audience, orgId], queryFn: () => labelDesigns.list(orgId) })
  const [id, setId] = useState('')
  const [printing, setPrinting] = useState(false)
  const [problem, setProblem] = useState('')
  const frame = useRef<HTMLIFrameElement | null>(null)
  const pageUrls = useRef<string[]>([])
  function clearFrame() {
    frame.current?.remove()
    for (const url of pageUrls.current) URL.revokeObjectURL(url)
    pageUrls.current = []
  }
  useEffect(() => clearFrame, [])
  const design = data?.designs.find(row => row.id === id)
  const sheet = design?.spec.page.sheet
  const capacity = design ? (sheet ? sheet.rows * sheet.columns : 1) : 40
  // Keep complete sheets together, including when a sheet has over 200 positions.
  const batch = design ? Math.min(200, Math.max(capacity, Math.floor(200 / capacity) * capacity)) : 40
  const size = sheet?.paper === 'a4' ? [210, 297] : sheet || !design ? [215.9, 279.4] : [design.spec.page.width, design.spec.page.height]
  const legacy = (items: number[]) => `/api/spools/labels/batch?spool_ids=${items.join(',')}&size=small`

  async function print(items: number[]) {
    clearFrame()
    const iframe = document.createElement('iframe')
    iframe.title = 'Printable spool labels'
    iframe.style.cssText = 'position:fixed;left:-10000px;top:0;width:1px;height:1px;border:0'
    document.body.appendChild(iframe)
    frame.current = iframe
    setPrinting(true); setProblem('')
    try {
      const doc = iframe.contentDocument!
      const style = doc.createElement('style')
      style.textContent = `@page {size:${size[0]}mm ${size[1]}mm;margin:0}html,body{margin:0} img{display:block;width:${size[0]}mm;height:${size[1]}mm}img+img{break-before:page}`
      doc.head.appendChild(style)
      for (let n = 1; n <= Math.ceil(items.length / capacity); n++) {
        const image = doc.createElement('img')
        image.alt = 'Spool labels, page ' + n
        if (design) {
          const blob = await renderLabelPage(design.id, items, n, orgId)
          if (!iframe.isConnected) return
          const url = URL.createObjectURL(blob)
          pageUrls.current.push(url)
          image.src = url
        } else {
          image.src = legacy(items)
        }
        doc.body.appendChild(image)
        await image.decode()
        if (!iframe.isConnected) return
      }
      iframe.contentWindow!.focus()
      iframe.contentWindow!.print()
    } catch (error) {
      setProblem(error instanceof Error && 'status' in error ? error.message : 'The label sheets could not be printed. Open the printable file and try again.')
    } finally { setPrinting(false) }
  }

  return <div className="space-y-3">
    <label>Label design<select className="block w-full border rounded p-2 bg-[var(--brand-surface)]" value={id}
      disabled={printing} onChange={e => { setId(e.target.value); setProblem('') }}>
      <option value="">Small labels on Letter paper</option>
      {data?.designs.map(row => <option key={row.id} value={row.id}>{row.name}{row.builtin ? ' (built-in)' : ''}</option>)}
    </select></label>
    {canDo('spools.edit') && <Link className="underline" to="/spools?view=label-designer">Label designer</Link>}
    <p className="text-sm">Print at 100% scale. All {ids.length} selected spools are included.</p>
    {Array.from({ length: Math.ceil(ids.length / batch) }, (_, i) => {
      const items = ids.slice(i * batch, (i + 1) * batch)
      return <div key={i} className="flex flex-wrap gap-3 items-center">
        {design?.max_labels_per_request && items.length > design.max_labels_per_request
          ? <p role="alert">Print fewer labels at a time: this design allows {design.max_labels_per_request} per request.</p>
          : <a href={design ? renderUrl(design.id, items, 'pdf', undefined, orgId) : legacy(items)} target="_blank" rel="noopener noreferrer"
          className="underline">Open label sheet {i + 1} ({items.length} labels)</a>}
        <button className="border rounded px-3 py-1" disabled={printing} onClick={() => print(items)}>Print {i + 1}</button>
      </div>
    })}
    {(error || problem) && <p role="alert">{problem || error?.message}</p>}
  </div>
}
