import { english } from '../i18n/translate'

export type SupportLevel = 'supported' | 'experimental' | 'unsupported'

// Mirror of backend/modules/printers/support_levels.py SUPPORT_TABLE. A backend contract
// test (test_printer_support_levels.py) fails if the two differ. One `key: 'level',` per line.
export const SUPPORT_LEVELS: Record<string, SupportLevel> = {
  bambu: 'supported',
  moonraker: 'supported',
  prusalink: 'supported',
  elegoo: 'supported',
  anycubic_lan: 'supported',
  octoprint: 'experimental',
  ultimaker: 'experimental',
  raise3d: 'experimental',
  elegoo_cc2: 'experimental',
}

export function capabilityCopy(t = english): Record<string, { note: string; state: (enabled: boolean) => string; label: string }> {
  return {
    cc2_controls: {
      note: t('support.lan'),
      state: enabled => enabled ? t('support.controls_on') : t('support.controls_off'),
      label: t('support.controls'),
    },
    cc2_sending: {
      note: t('jobs.protocol'),
      state: enabled => enabled ? t('support.manual_on') : t('support.manual_off'),
      label: t('support.send'),
    },
    dispatch: {
      note: t('support.sdcp'),
      state: enabled => enabled ? t('support.dispatch_on') : t('support.dispatch_off'),
      label: t('support.send'),
    },
  }
}

// Mirror of support_levels.GATED_CAPABILITIES; these types remain Supported overall.
export const GATED_CAPABILITIES: Record<string, readonly string[]> = { elegoo: ['dispatch'] }

export function optInApplies(apiType?: string | null): boolean {
  const key = (apiType ?? '').trim().toLowerCase()
  return !isMonitorOnlyType(key) && (supportLevelOfType(key) === 'experimental' || !!GATED_CAPABILITIES[key]?.length)
}

// Mirror of backend support_levels.MONITOR_ONLY: Experimental types with no job sending or controls yet.
export const MONITOR_ONLY_TYPES: ReadonlySet<string> = new Set(['ultimaker', 'raise3d'])

export function isMonitorOnlyType(apiType?: string | null): boolean {
  return MONITOR_ONLY_TYPES.has((apiType ?? '').trim().toLowerCase())
}

export function experimentalWarning(apiType?: string | null, t = english): string {
  const key = (apiType ?? '').trim().toLowerCase()
  if (key === 'elegoo_cc2') return t('support.lan')
  if (key === 'raise3d') return t('support.raise3d')
  if (key === 'ultimaker') return t('support.ultimaker')
  return key === 'octoprint' ? t('support.octo') : t('support.generic')
}

/** Level for a type; null for a manual printer, 'unsupported' for an unknown type. */
export function supportLevelOfType(apiType?: string | null): SupportLevel | null {
  const key = (apiType ?? '').trim().toLowerCase()
  if (!key) return null
  return SUPPORT_LEVELS[key] ?? 'unsupported'
}

/** The server's level when it sent one, otherwise the table. */
export function supportLevelOfPrinter(printer?: { support_level?: unknown; api_type?: string | null } | null): SupportLevel | null {
  const reported = printer?.support_level
  if (reported === 'supported' || reported === 'experimental' || reported === 'unsupported') return reported
  return supportLevelOfType(printer?.api_type)
}

export interface PrinterTypeOption { value: string; label: string; disabled?: boolean }

export const PRINTER_TYPE_OPTIONS: PrinterTypeOption[] = [
  { value: 'bambu', label: 'Bambu Lab (X1C, P1S, A1, etc.)' },
  { value: 'moonraker', label: 'Klipper / Moonraker' },
  { value: 'prusalink', label: 'Prusa (PrusaLink)' },
  { value: 'elegoo', label: 'Elegoo (SDCP)' },
  { value: 'anycubic_lan', label: 'Anycubic LAN (monitor only)' },
  { value: 'octoprint', label: 'OctoPrint' },
  { value: 'elegoo_cc2', label: 'Elegoo Centauri Carbon 2' },
  { value: 'ultimaker', label: 'Ultimaker' },
  { value: 'raise3d', label: 'Raise3D' },
]

export function printerTypeLabel(option: PrinterTypeOption, t = english): string {
  if (option.value === 'anycubic_lan' && t.locale !== 'en') return t('setupPrinter.anycubic_lan_monitor_only')
  if (option.value === 'bambu' && t.locale !== 'en') return t('setupPrinter.bambu_lab_x1c_p1s_a1_etc')
  if (option.value === 'elegoo_cc2') return t('setupPrinter.label_experimental', { label: option.label })
  const label = option.value === 'raise3d' ? t('setupPrinter.raise3d_label') : option.label
  return supportLevelOfType(option.value) === 'experimental' ? t('setupPrinter.label_experimental_2', { label }) : label
}
