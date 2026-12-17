import { english } from '../../i18n/translate'
import { education } from '../../api'
import type { EducationCostCenter, User } from '../../types'

export function slicerCentersQuery(user?: User) {
  return {
    queryKey: ['slicer-centers', user?.id, user?.role, user?.group_id],
    retry: false,
    queryFn: async () => {
      const items: EducationCostCenter[] = []
      const seen = new Set<string | undefined>()
      let cursor: string | undefined
      do {
        if (seen.has(cursor) || seen.size >= 50) throw new Error('Could not finish loading cost centers')
        seen.add(cursor)
        const page = await education.listCenters({ cursor, limit: 100 })
        items.push(...page.items)
        cursor = page.next_cursor || undefined
      } while (cursor)
      return items
    },
  }
}

// Enable a download only after its import, Test and upload work in the real slicer.
export const verifiedDownloads = {
  OrcaSlicer: false,
  PrusaSlicer: false,
  SuperSlicer: false,
  'Bambu Studio': false,
}
export type DownloadSlicer = keyof typeof verifiedDownloads
export type Slicer = DownloadSlicer | 'Cura'
export const slicers: Slicer[] = [...Object.keys(verifiedDownloads) as DownloadSlicer[], 'Cura']

export function setupSteps(slicer: Slicer, t = english): string[] {
  switch (slicer) {
    case 'OrcaSlicer': return [
      t('slicerSetup.choose'),
      t('slicerSetup.octo'),
      t('slicerSetup.send'),
    ]
    case 'PrusaSlicer':
    case 'SuperSlicer': return [
      t('slicerSetup.preset'),
      t('slicerSetup.host'),
      t('slicerSetup.physical'),
    ]
    case 'Bambu Studio': return [
      t('slicerSetup.non_bambu'),
      t('slicerSetup.octoprint'),
      t('slicerSetup.test'),
    ]
    case 'Cura': return [
      t('slicerSetup.disk'),
      t('slicerSetup.upload'),
    ]
  }
}

export function connectionFile(slicer: DownloadSlicer, address: string, key: string, parent: string, id: number) {
  const name = `ODIN ${id}`
  if (slicer === 'PrusaSlicer' || slicer === 'SuperSlicer') {
    // preset_names is a semicolon-separated list of C-style quoted strings.
    const preset = JSON.stringify(parent)
    return { filename: `ODIN-${id}.ini`, type: 'text/plain', content: [
      `[physical_printer:${name}]`, `preset_names = ${preset}`, 'host_type = octoprint',
      `print_host = ${address}`, `printhost_apikey = ${key}`, '',
    ].join('\n') }
  }
  const preset = {
    type: 'machine', name, from: 'User', inherits: parent, printer_settings_id: name,
    host_type: 'octoprint', print_host: address, printhost_apikey: key,
    ...(slicer === 'OrcaSlicer' && { bbl_use_printhost: '1', use_3mf: '1' }),
  }
  return { filename: `ODIN-${id}.json`, type: 'application/json', content: JSON.stringify(preset, null, 2) + '\n' }
}
