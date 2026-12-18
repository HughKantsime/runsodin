import type { SettlementPreview, SettlementQueueRow } from '../types'

export function queuePrint(id: number): SettlementQueueRow {
  return {
    archive_id: id, job_id: id + 100, print_name: `Bracket ${id}`, printer_id: 7, printer_name: 'Workshop',
    completed_at: '2026-12-01T17:30:00Z', later_balance: false, hidden_usage: false,
    cause: { code: 'unknown_material_quantity', title: 'Check the amount', next_step: 'Review the spool.' },
    lines: [{ slot_number: 1, spool_id: 17, spool_label: 'Spool 17 · Blue', grams: 40, amount_source: 'measured',
      spool_link: 'start_snapshot' }],
    balances: [{ spool_id: 17, balance_before: 30, deduction_g: 40, balance_after: -10 }],
  }
}

export function printPreview(id: number): SettlementPreview {
  return {
    archive_id: id, job_id: id + 100, cause: queuePrint(id).cause, accounting_state: 'unresolved',
    accounting_reason: 'unknown_material_quantity', settleable: true, grams: { measured: 40, sliced_estimate: 42 },
    suggested: [{ slot_number: 1, spool_id: 17, spool_label: 'Spool 17 · Blue', grams: 40, remaining_g: 30,
      amount_source: 'measured', spool_link: 'start_snapshot' }],
    balance_set_after_print: [], prior_usage: null, manual_usage: [], not_settleable: null,
  }
}
