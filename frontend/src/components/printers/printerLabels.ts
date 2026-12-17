import type { Translate } from '../../i18n/translate'

export function nozzleType(value: string, t: Translate) {
  if (t.locale === 'en') return value
  switch (value) {
    case 'tungsten_carbide':
    case 'Tungsten carbide': return t('setupPrinter.carbide')
    case 'Hardened steel':
    case 'hardened_steel': return t('setupPrinter.hardened_steel')
    case 'Stainless steel':
    case 'stainless_steel': return t('setupPrinter.stainless_steel')
    case 'brass': return t('setupPrinter.brass')
    case 'copper': return t('setupPrinter.copper_alloy')
    case 'ruby': return t('setupPrinter.ruby')
    default: return value
  }
}

export function connectionState(state: string, t: Translate) {
  if (t.locale === 'en') return state
  switch (state) {
    case 'connected': return t('setupPrinter.connected')
    case 'ready': return t('badge.ready')
    case 'idle': return t('printers.idle')
    case 'printing': return t('printers.printing')
    case 'paused': return t('printers.paused')
    case 'failed': return t('jobs.failed')
    case 'finished': return t('setupPrinter.finished')
    case 'preparing': return t('setupPrinter.preparing')
    case 'degraded': return t('setupPrinter.degraded')
    case 'error': return t('common.error')
    case 'offline': return t('printers.offline')
    case 'unknown': return t('common.unknown')
    case 'startup': return t('setupPrinter.starting_up')
    case 'shutdown': return t('setupPrinter.shut_down')
    case 'disconnected': return t('setupPrinter.disconnected')
    default: return state
  }
}

export function cameraState(status: string, t: Translate) {
  if (t.locale === 'en') return status
  switch (status) {
    case 'live': return t('camera.live')
    case 'connecting': return t('camera.connecting')
    case 'disconnected': return t('setupPrinter.disconnected')
    case 'error': return t('common.error')
    case 'mjpeg': return 'MJPEG'
    default: return status
  }
}
