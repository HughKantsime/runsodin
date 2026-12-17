import { useTranslation } from '../../contexts/I18nContext'
import { materialLabel } from '../../utils/shared'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, Printer, XCircle } from 'lucide-react'
import toast from 'react-hot-toast'
import SubmissionSliceInfo from './SubmissionSliceInfo'
import { education } from '../../api'
import type { ApiError } from '../../api/client'
import type { EducationSubmission, EducationAMSReport, EducationApprovalRequest } from '../../types'
import { Button, Modal, Select, Textarea } from '../ui'

interface ReviewDecisionModalProps {
  audience?: string
  submission: EducationSubmission | null
  onClose: () => void
}

export default function ReviewDecisionModal({ submission, onClose, audience = '' }: ReviewDecisionModalProps) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const [printerId, setPrinterId] = useState('')
  const [reason, setReason] = useState('')
  const [approvalError, setApprovalError] = useState('')
  const [rejectError, setRejectError] = useState('')
  const [filamentSupply, setFilamentSupply] = useState('')
  const [tray, setTray] = useState('')
  const [amsReport, setAMSReport] = useState<EducationAMSReport | null>(null)
  const [reportFresh, setReportFresh] = useState(false)
  const [savedApprovals, setSavedApprovals] = useState(() => new Map<string, EducationApprovalRequest>())
  const readBusy = useRef(false)
  const approvalBusy = useRef(false)
  const identity = `${submission?.id}:${submission?.lifecycle_revision}`
  const operationContext = useRef({ identity, epoch: 0 })
  if (operationContext.current.identity !== identity) {
    operationContext.current = { identity, epoch: operationContext.current.epoch + 1 }
  }
  const submissionScope = `${identity}:${operationContext.current.epoch}`
  const currentSubmissionScope = useRef(submissionScope)
  currentSubmissionScope.current = submissionScope
  useEffect(() => () => { currentSubmissionScope.current = ''; currentReadScope.current = '' }, [])
  const savedApproval = savedApprovals.get(identity)
  const approvalAttempted = !!savedApproval

  useEffect(() => {
    if (!amsReport) { setReportFresh(false); return }
    setReportFresh(true)
    // The server checks its own receipt age. Leave room for network and staging.
    const timer = setTimeout(() => setReportFresh(false), 110_000)
    return () => clearTimeout(timer)
  }, [amsReport])

  const printerQuery = useQuery({
    queryKey: ['education-center-printers', submission?.cost_center_id],
    queryFn: () => education.listCenterPrinters(submission!.cost_center_id),
    enabled: !!submission,
  })
  const printers = printerQuery.data?.items || []

  useEffect(() => {
    setPrinterId('')
    setReason('')
    setRejectError('')
    setApprovalError('')
    setFilamentSupply('')
    setTray('')
    setAMSReport(null)
    if (savedApproval) {
      setPrinterId(String(savedApproval.printer_id))
      setFilamentSupply(savedApproval.ams_mapping ? 'ams' : 'default')
      setTray(String(savedApproval.ams_mapping?.[0].target_slot || ''))
    }
  }, [submission?.id, submission?.lifecycle_revision])

  const selectedPrinter = useMemo(
    () => printers.find((printer) => String(printer.printer_id) === printerId),
    [printerId, printers],
  )
  const compatibilityQuery = useQuery({
    queryKey: [
      'education-compatibility',
      submission?.id,
      submission?.lifecycle_revision,
      printerId,
    ],
    queryFn: () => education.previewCompatibility(
      submission!.id,
      Number(printerId),
      submission!.lifecycle_revision,
    ),
    enabled: !!submission && !!selectedPrinter,
  })

  const finish = async (message: string, scope = currentSubmissionScope.current) => {
    if (scope !== currentSubmissionScope.current) return
    toast.success(message)
    await queryClient.invalidateQueries({ queryKey: ['education-submissions'] })
    await queryClient.invalidateQueries({ queryKey: ['education-centers'] })
    if (scope === currentSubmissionScope.current) onClose()
  }

  const isBambu = selectedPrinter?.api_type === 'bambu'
  const usesAMS = isBambu && filamentSupply === 'ams'
  const readScope = `${submissionScope}:${printerId}:${tray}:${filamentSupply}`
  const currentReadScope = useRef(readScope)
  currentReadScope.current = readScope
  const readAMS = useMutation({
    mutationFn: async (selection: { id: number; revision: number; printer: number; tray: number; scope: string }) => {
      const report = await education.readAMS(selection.id, {
        revision: selection.revision, printer_id: selection.printer, selected_slots: [selection.tray],
      })
      if (!report) throw new Error(t('edu.tray_read_unavailable_sign_in_again_and'))
      return report
    },
    onSuccess: (report, selection) => {
      if (selection.scope !== currentReadScope.current) return
      setAMSReport(report); setApprovalError('')
    },
    onError: (mutationError: Error, selection) => {
      if (selection.scope !== currentReadScope.current) return
      setAMSReport(null); setApprovalError(mutationError.message)
    },
    onSettled: () => { readBusy.current = false },
  })

  const approve = useMutation({
    mutationFn: async (operation: { id: number; body: EducationApprovalRequest; scope: string; identity: string }) => {
      const result = await education.approveSubmission(operation.id, operation.body)
      const expected = operation.body
      if (!result || result.id !== operation.id || result.approved_printer_id !== expected.printer_id
          || (expected.ams_mapping && (
            JSON.stringify(result.ams_mapping) !== JSON.stringify(expected.ams_mapping.map((entry) => entry.target_slot - 1))
            || result.ams_generation_id !== expected.ams_generation_id || result.plate_index !== expected.plate_index
            || !Number.isInteger(result.print_file_id) || !(result.print_file_id! > 0)
            || !/^[a-f0-9]{64}$/.test(result.payload_sha256 || '')
          ))) {
        throw new Error(t('edu.approval_result_unconfirmed_retry_the_same_request'))
      }
      return result
    },
    onSuccess: async (_, operation) => {
      await queryClient.invalidateQueries({ queryKey: ['education-submissions'] })
      if (operation.scope !== currentSubmissionScope.current) return
      await finish(t('edu.submission_approved_and_queued'), operation.scope)
    },
    onError: (mutationError: ApiError, operation) => {
      // An unconfirmed AMS commit may already have saved this command.
      if (mutationError.retriable === false && mutationError.reason !== 'approval_unconfirmed') {
        setSavedApprovals(previous => {
          const next = new Map(previous)
          next.delete(operation.identity)
          return next
        })
      }
      if (operation.scope === currentSubmissionScope.current) setApprovalError(mutationError.message)
    },
    onSettled: () => { approvalBusy.current = false },
  })

  const showApprovalRetry = approvalAttempted && !approve.isPending

  const reject = useMutation({
    mutationFn: (operation: { id: number; revision: number; reason: string; scope: string }) =>
      education.rejectSubmission(operation.id, {
        revision: operation.revision, reason: operation.reason, command_id: crypto.randomUUID(),
      }),
    onSuccess: (_, operation) => finish(t('edu.submission_returned_to_the_student'), operation.scope),
    onError: (mutationError: Error, operation) => {
      if (operation.scope === currentSubmissionScope.current) setRejectError(mutationError.message)
    },
  })

  return (
    <Modal isOpen={!!submission} onClose={onClose} title={t('edu.review_submission')} size="lg">
      {submission && (
        <div className="space-y-5 break-words">
          <div className="rounded-md bg-[var(--brand-surface)] p-4">
            <p className="font-medium text-[var(--brand-text-primary)]">{submission.item_name}</p>
            <p className="mt-1 text-xs text-[var(--brand-text-secondary)]">
              {t('edu.submitted_by', { name: submission.submitter_username, revision: submission.lifecycle_revision })}
            </p>
          </div>

          <section aria-labelledby="review-approve-title" className="space-y-3">
            <div className="flex items-center gap-2">
              <Printer size={16} className="text-[var(--brand-primary)]" />
              <h3 id="review-approve-title" className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.approve_to_a_printer')}</h3>
            </div>
            <SubmissionSliceInfo audience={audience} id={submission.id} revision={submission.lifecycle_revision} printerId={printerId ? Number(printerId) : undefined} />
            <Select
              label={t('edu.authorized_printer')}
              value={printerId}
              onChange={(event) => {
                setPrinterId(event.target.value)
                setFilamentSupply('')
                setTray('')
                setAMSReport(null)
                setApprovalError('')
              }}
              disabled={printerQuery.isLoading || readAMS.isPending || approvalAttempted}
            >
              <option value="">{t('archive.select_a_printer')}</option>
              {printers.map((printer) => (
                <option key={printer.printer_id} value={printer.printer_id}>
                  {printer.name} · {printer.machine_type || printer.api_type || t('card.model')}
                </option>
              ))}
            </Select>
            {selectedPrinter && compatibilityQuery.isLoading && (
              <p role="status" className="text-xs text-[var(--brand-text-secondary)]">
                {t('edu.checking_file_bed_nozzle_material_and_protocol')}
              </p>
            )}
            {compatibilityQuery.data && (
              <div
                className="rounded-md bg-[var(--brand-surface)] p-3 text-xs"
                role="status"
              >
                <p className={compatibilityQuery.data.compatible
                  ? 'text-[var(--status-completed)]'
                  : 'text-[var(--status-failed)]'}
                >
                  {compatibilityQuery.data.compatible
                    ? t('edu.file_and_printer_are_compatible')
                    : t('edu.this_printer_is_not_compatible')}
                </p>
                {compatibilityQuery.data.reasons.length > 0 && (
                  <ul className="mt-2 list-disc space-y-1 pl-4 text-[var(--brand-text-secondary)]">
                    {compatibilityQuery.data.reasons.map((item) => <li key={item}>{item}</li>)}
                  </ul>
                )}
              </div>
            )}
            {compatibilityQuery.error && (
              <p role="alert" className="text-xs text-[var(--status-failed)]">
                {compatibilityQuery.error.message}
              </p>
            )}
            {isBambu && (
              <div className="space-y-3">
                <Select label={t('edu.filament_supply')} value={filamentSupply}
                  disabled={readAMS.isPending || approvalAttempted}
                  onChange={(event) => {
                    setFilamentSupply(event.target.value)
                    setAMSReport(null)
                    setApprovalError('')
                  }}>
                  <option value="">{t('edu.select_filament_supply')}</option>
                  <option value="default">{t('edu.printer_default_no_explicit_ams_selection')}</option>
                  <option value="ams">{t('edu.ams_tray')}</option>
                </Select>
                {filamentSupply === 'default' && (
                  <p className="text-xs text-[var(--brand-text-secondary)]">
                    {t('edu.this_keeps_the_existing_printer_default_workflow')}
                  </p>
                )}
                {usesAMS && (
                  <>
                    <p className="text-xs text-[var(--brand-text-secondary)]">
                      {t('edu.ams_approval_currently_supports_one_plate_and')}
                    </p>
                    <Select label={t('edu.physical_ams_tray')} value={tray}
                      disabled={readAMS.isPending || approvalAttempted}
                      onChange={(event) => { setTray(event.target.value); setAMSReport(null); setApprovalError('') }}>
                      <option value="">{t('edu.select_tray_number')}</option>
                      {Array.from({ length: 16 }, (_, index) => (
                        <option key={index + 1} value={index + 1}>{t('edu.tray', { number: index + 1 })}</option>
                      ))}
                    </Select>
                    <Button onClick={() => { if (readBusy.current) return; readBusy.current = true; setAMSReport(null); setApprovalError(''); readAMS.mutate({ id: submission.id, revision: submission.lifecycle_revision, printer: Number(printerId), tray: Number(tray), scope: readScope }) }}
                      loading={readAMS.isPending} disabled={!tray || approvalAttempted || reject.isPending}>
                      {t('edu.read_selected_tray')}
                    </Button>
                    {amsReport && (
                      <p role="status" className="text-xs text-[var(--brand-text-secondary)]">
                        {t('edu.tray_report', { number: tray, material: materialLabel(amsReport.trays.find((item) => item.slot_number === Number(tray))?.material || t('spoolTag.unknown')) })}
                        {' '}{reportFresh ? t('edu.current_report_received') : t('edu.report_expired_read_the_tray_again')}
                        {' '}{t('edu.confirm_filament_is_loaded_and_routed_correctly')}
                      </p>
                    )}
                  </>
                )}
              </div>
            )}
            <Button
              className="w-full sm:w-auto"
              onClick={() => {
                if (approvalBusy.current) return
                approvalBusy.current = true
                setApprovalError('')
                const body = savedApproval ?? {
                  revision: submission.lifecycle_revision, printer_id: Number(printerId),
                  command_id: crypto.randomUUID(),
                  ...(usesAMS ? {
                    ams_mapping: [{ source_slot: 0, target_slot: Number(tray) }],
                    ams_generation_id: amsReport!.generation_id, plate_index: 0,
                  } : {}),
                }
                if (!savedApproval) {
                  setSavedApprovals(previous => new Map(previous).set(identity, body))
                }
                approve.mutate({ id: submission.id, body, scope: submissionScope, identity })
              }}
              loading={approve.isPending}
              disabled={
                (!approvalAttempted && !selectedPrinter)
                || readAMS.isPending
                || (!approvalAttempted && isBambu && !filamentSupply)
                || (!approvalAttempted && usesAMS && (!reportFresh || !amsReport?.trays.some((item) => item.slot_number === Number(tray) && item.material_state === 'reported' && !!item.material)))
                || reject.isPending
                || (!approvalAttempted && compatibilityQuery.isLoading)
                || (!approvalAttempted && !compatibilityQuery.data?.compatible)
              }
              icon={CheckCircle2}
            >
              {showApprovalRetry ? t('edu.retry_approval') : t('edu.approve_and_queue')}
            </Button>
            {approvalError && <p role="alert" className="text-sm text-[var(--status-failed)]">{approvalError}</p>}
            {showApprovalRetry && approvalError && (
              <p className="text-xs text-[var(--brand-text-secondary)]">
                {t('edu.retry_uses_the_same_approval_request_if')}
              </p>
            )}
          </section>

          <section aria-labelledby="review-reject-title" className="border-t border-[var(--brand-card-border)] pt-4">
            <div className="mb-3 flex items-center gap-2">
              <XCircle size={16} className="text-[var(--status-failed)]" />
              <h3 id="review-reject-title" className="text-sm font-semibold text-[var(--brand-text-primary)]">{t('edu.return_to_student')}</h3>
            </div>
            <Textarea
              label={t('common.reason')}
              value={reason}
              maxLength={1000}
              rows={3}
              onChange={(event) => {
                setReason(event.target.value)
                setRejectError('')
              }}
              placeholder={t('edu.explain_what_needs_to_change_before_resubmission')}
            />
            <Button
              variant="danger"
              className="mt-3 w-full sm:w-auto"
              onClick={() => {
                setRejectError('')
                reject.mutate({ id: submission.id, revision: submission.lifecycle_revision, reason, scope: submissionScope })
              }}
              loading={reject.isPending}
              disabled={!reason.trim() || approve.isPending || readAMS.isPending || approvalAttempted}
            >
              {t('edu.reject_submission')}
            </Button>
            {rejectError && <p role="alert" className="mt-3 text-sm text-[var(--status-failed)]">{rejectError}</p>}
          </section>
        </div>
      )}
    </Modal>
  )
}
