import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { canDo } from '../../permissions'
import { Link } from 'react-router-dom'
import { labelDesigns, pieceLabelDesigns, renderLabelPage, renderSerialPage, renderUrl, serialRenderPath, type SerialGroup } from '../../api/labelDesigns'

type Props = { audience: string; orgId?: number | null } & (
  { subject?: 'spool'; ids: number[] } | { subject: 'piece'; groups: SerialGroup[] }
)

export default function PrintLabelSheets(props: Props) {
  const { t } = useTranslation()
  const { audience, orgId = null } = props
  const piece = props.subject === 'piece'
  const { data, error } = useQuery({ queryKey: [piece ? 'piece-label-designs' : 'label-designs', audience, orgId],
    queryFn: () => (piece ? pieceLabelDesigns : labelDesigns).list(orgId) })
  const [id, setId] = useState(piece ? 'serial' : '')
  const [format, setFormat] = useState<'pdf' | 'png'>('pdf')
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

  async function print(items: number[], group?: SerialGroup) {
    clearFrame()
    const iframe = document.createElement('iframe')
    iframe.title = piece ? t('labels.serial_labels') : t('labels.spool_labels')
    iframe.style.cssText = 'position:fixed;left:-10000px;top:0;width:1px;height:1px;border:0'
    document.body.appendChild(iframe)
    frame.current = iframe
    setPrinting(true); setProblem('')
    try {
      const doc = iframe.contentDocument!
      const style = doc.createElement('style')
      style.textContent = `@page {size:${size[0]}mm ${size[1]}mm;margin:0}html,body{margin:0} img{display:block;width:${size[0]}mm;height:${size[1]}mm}img+img{break-before:page}`
      doc.head.appendChild(style)
      for (let n = 1; n <= Math.ceil((group?.serials.length ?? items.length) / capacity); n++) {
        const image = doc.createElement('img')
        image.alt = piece ? t('labels.serial_page', { page: n }) : t('labels.spool_page', { page: n })
        if (design) {
          const blob = group ? await renderSerialPage(design.id, group, n) : await renderLabelPage(design.id, items, n, orgId)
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
      setProblem(error instanceof Error && 'status' in error ? requestMessage(error, t) : t('labels.error'))
    } finally { setPrinting(false) }
  }

  const batches: { ids: number[]; group?: SerialGroup; count: number }[] = []
  if (props.subject === 'piece') {
    const limit = Math.min(200, design?.max_labels_per_request ?? 200)
    const chunk = Math.max(1, Math.floor(limit / capacity) * capacity || limit)
    for (const group of props.groups) {
      for (let i = 0; i < group.serials.length;) {
        let serials = group.serials.slice(i, i + chunk)
        // The last PNG page has the longest URL of any request for this batch.
        while (serials.length > 1) {
          const pages = Math.ceil(serials.length / capacity)
          const path = serialRenderPath(id, { ...group, serials }, 'png', pages)
          if (path.slice(path.indexOf('?') + 1).length <= 4000) break
          const half = pages > 1 ? Math.floor(pages / 2) * capacity : Math.ceil(serials.length / 2)
          serials = serials.slice(0, half)
        }
        batches.push({ ids: [], group: { ...group, serials }, count: serials.length })
        i += serials.length
      }
    }
  } else {
    for (let i = 0; i < props.ids.length; i += batch) {
      const ids = props.ids.slice(i, i + batch)
      batches.push({ ids, count: ids.length })
    }
  }

  const total = batches.reduce((sum, batch) => sum + batch.count, 0)
  return <div className="space-y-3">
    <label>{t('labels.layout')}<select className="block w-full border rounded p-2 bg-[var(--brand-surface)]" value={id}
      disabled={printing} onChange={e => { setId(e.target.value); setProblem('') }}>
      {!piece && <option value="">{t('labels.small')}</option>}
      {data?.designs.map(row => <option key={row.id} value={row.id}>{row.name}{row.builtin ? t('labels.built_in') : ''}</option>)}
    </select></label>
    {!piece && canDo('spools.edit') && <Link className="underline" to="/spools?view=label-designer">{t('spools.designer')}</Link>}
    {piece && <label>{t('labels.format')}<select value={format} onChange={e => setFormat(e.target.value as 'pdf' | 'png')}>
      <option value="pdf">PDF</option><option value="png">PNG</option>
    </select></label>}
    <p className="text-sm">{piece ? t('labels.pieces', { count: total }) : t('labels.spools', { count: total })}</p>
    {batches.map(({ ids, group, count }, i) => {
      if (group && !design) return null
      const png = group && format === 'png'
      const pages = png ? Math.ceil(count / capacity) : 1
      return <div key={i} className="flex flex-wrap gap-3 items-center">
        {group && <details><summary>{t('labels.job', { id: group.job_id, attempt: group.attempt })}</summary>
          <img loading="lazy" className="max-w-full max-h-72" alt={t('labels.first')}
            src={'/api' + serialRenderPath(id, group, 'png', 1)} />
        </details>}
        {design?.max_labels_per_request && count > design.max_labels_per_request
          ? <p role="alert">{t('labels.limit', { count: design.max_labels_per_request })}</p>
          : Array.from({ length: pages }, (_, n) => {
            const href = group ? '/api' + serialRenderPath(id, group, format, pages > 1 ? n + 1 : undefined)
              : design ? renderUrl(design.id, ids, 'pdf', undefined, orgId) : legacy(ids)
            return <a key={n} href={href} target="_blank" rel="noopener noreferrer" className="underline">
              {png ? t('labels.open_page', { sheet: i + 1, page: n + 1 }) : t('labels.open', { sheet: i + 1, count })}</a>
          })}
        <button className="border rounded px-3 py-1" disabled={printing} onClick={() => print(ids, group)}>{t('labels.print', { number: i + 1 })}</button>
      </div>
    })}
    {(error || problem) && <p role="alert">{problem || requestMessage(error, t)}</p>}
  </div>
}
