import type { Translate } from '../../i18n/translate'

export function outputLabel(kind: string, t: Translate) {
  if (t.locale === 'en') return kind
  return kind === 'main' ? t('outside.main_product') : kind === 'flush' ? t('outside.sellable_flush_product') : kind
}

export function commitmentLabel(state: string, t: Translate) {
  const labels: Record<string, string> = {
    not_enrolled: t('commitment.not_enrolled'),
    quote_review: t('commitment.review_the_existing_order_quote'),
    payment_unconfirmed: t('commitment.payment_not_confirmed'),
    partial_payment: t('commitment.partial_payment_recorded'),
    address_unconfirmed: t('commitment.confirm_the_shipping_address'),
    paid_committed: t('commitment.manually_confirmed_paid_commitment'),
    quote_changed: t('commitment.order_quote_or_contents_changed'),
    cancelled_payment_review: t('commitment.cancelled_received_payment_needs_refund'),
    cancelled: t('order.cancelled'),
    dispatched: t('commitment.physical_parcel_handoff_recorded'),
    dispatch_review: t('commitment.handoff_retained_underlying_order_needs'),
  }
  return Object.prototype.hasOwnProperty.call(labels, state) ? labels[state] : state
}
