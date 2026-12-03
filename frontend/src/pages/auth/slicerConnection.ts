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

export function setupSteps(slicer: Slicer): string[] {
  switch (slicer) {
    case 'OrcaSlicer': return [
      'Select your printer. For a Bambu printer, turn on “Use 3rd-party print host” in its advanced settings and turn off printer agents if enabled.',
      'Open the printer connection settings and choose Octo/Klipper.',
      'Paste the address and API key, click Test, then save. Use Print for a non-Bambu profile or Print plate for a Bambu profile to send the sliced plate.',
    ]
    case 'PrusaSlicer':
    case 'SuperSlicer': return [
      'Open the printer preset menu and choose Add physical printer.',
      'Choose the matching printer preset and set the host type to OctoPrint.',
      'Paste the address and API key, click Test, then save. Select this physical printer when sending a file.',
    ]
    case 'Bambu Studio': return [
      'Select a non-Bambu printer profile. To send to a Bambu printer, use OrcaSlicer with its third-party print host setting.',
      'Open the printer connection settings and choose OctoPrint.',
      'Paste the address and API key, click Test, then save.',
    ]
    case 'Cura': return [
      'Slice the plate in Cura and choose Save to Disk.',
      'Open Upload in ODIN and select the saved G-code file.',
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
