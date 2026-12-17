import { requestMessage } from '../../i18n/requestError'
import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import Table from '../ui/Table'
import { useState } from 'react'
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query'
import { filaments, spools } from '../../api/inventory'
import { Button, Modal } from '../ui'
import { csvExample, previewCsv, type PreviewRow } from './receivingCsv'

export default function BulkReceive({ onClose, onReceived }: { onClose: () => void; onReceived: (ids: number[]) => void }) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const [csv, setCsv] = useState(''), [error, setError] = useState('')
  const [importId, setImportId] = useState<string>(() => crypto.randomUUID())
  const [preview, setPreview] = useState<PreviewRow[] | null>(null)
  const library = useQuery({ queryKey: ['filaments', 'receiving'], queryFn: filaments.list })
  const receive = useMutation({ mutationFn: spools.receiveBulk, retry: false,
    onSuccess: result => { client.invalidateQueries({ queryKey: ['spools'] }); client.invalidateQueries({ queryKey: ['filaments'] }); onReceived(result.spools.map(s => s.id)) } })
  const change = (text: string) => { setCsv(text); setPreview(null); setError(''); receive.reset() }
  return <Modal closeLabel={t('common.close')} isOpen title={t('receipt.title')} onClose={() => { if (!receive.isPending) onClose() }}>
    <div className="space-y-3">
      <p>{t('receipt.instruction')}</p>
      <label className="block">{t('receipt.id')}<input aria-label={t('receipt.id')} value={importId} disabled={receive.isPending} onChange={e => { setImportId(e.target.value); receive.reset() }} /></label>
      <p className="text-sm">{t('receipt.keep', { id: importId })}</p>
      <label className="block">{t('receipt.file')}<input aria-label={t('receipt.file')} type="file" accept=".csv,text/csv" disabled={receive.isPending} onChange={async e => {
        const file = e.target.files?.[0]; if (!file) return
        if (file.size > 1000000) { setError(t('receipt.large')); return }
        try { change(await file.text()) } catch { setError(t('receipt.unreadable')) }
      }} /></label>
      <label className="block">{t('receipt.rows')}<textarea aria-label={t('receipt.rows')} rows={6} className="w-full bg-[var(--brand-input-bg)]" value={csv} disabled={receive.isPending} onChange={e => change(e.target.value)} /></label>
      <pre className="text-xs whitespace-pre-wrap">{csvExample}</pre>
      <p className="text-xs">{t('receipt.optional')}</p>
      {library.isError && <p role="alert">{t('receipt.failed')} <button onClick={() => library.refetch()}>{t('common.retry')}</button></p>}
      <Button disabled={!library.data || receive.isPending} onClick={() => { try { setPreview(previewCsv(csv, library.data!, t)); setError(''); receive.reset() } catch (e) { setPreview(null); setError((e as Error).message) } }}>{t('receipt.preview')}</Button>
      {preview && <div className="overflow-x-auto"><Table className="w-full text-sm"><thead><tr>{[t('receipt.line'), t('spools.material'), t('spools.color'), t('receipt.rolls'), t('receipt.weights'), t('receipt.location'), t('receipt.vendor'), t('receipt.review')].map(h => <th key={h}>{h}</th>)}</tr></thead><tbody>
        {preview.map(({ row, errors, newProduct }, i) => <tr key={i}>
          <td>{row.brand} {row.product_line}</td><td>{materialLabel(row.material)}</td><td>{row.color_name || t('spools.unknown_color')} {row.color_hex}</td><td>{row.quantity}</td><td>{row.initial_weight_g} / {row.spool_weight_g}</td><td>{row.storage_location} / {row.sealed ? t('receipt.sealed') : t('receipt.open')}</td><td>{row.vendor} {row.note}</td>
          <td>{newProduct ? t('receipt.new') : t('receipt.existing')}{errors.map(e => <p role="alert" key={e}>{e}</p>)}</td></tr>)}
      </tbody></Table></div>}
      {(error || receive.isError) && <p role="alert">{error || requestMessage(receive.error, t)}</p>}
      {preview && <Button disabled={receive.isPending || preview.some(r => r.errors.length) || !/^[A-Za-z0-9_-]{1,100}$/.test(importId)} onClick={() => receive.mutate({ import_id: importId, rows: preview.map(r => r.row) })}>{t('receipt.confirm')}</Button>}
    </div>
  </Modal>
}
