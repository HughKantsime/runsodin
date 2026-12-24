import { render, screen, cleanup } from '@testing-library/react'
import { afterEach, expect, it } from 'vitest'
import ArchiveMaterial, { ArchiveFilament } from './ArchiveMaterial'
afterEach(cleanup)

it.each([['PLA','spool','PLA'], ['PLA,PETG,ABS,TPU','file','PLA + PETG + ABS +1 (from file)'], ['PETG','job','PETG (from job)']] as const)('shows %s with its source', (names,source,expected) => {
  const { container } = render(<ArchiveMaterial archive={{materials:names.split(',').map(material => ({material,grams:null})),material_source:source}} />)
  expect(container).toHaveTextContent(expected)
})
it('explains missing material', () => {
  render(<ArchiveMaterial archive={{materials:[], material_source:null}} />)
  expect(screen.getByTitle('Not recorded for this print')).toHaveTextContent('—')
})
it('labels the corrected total separately from the original AMS reading', () => {
  const { container } = render(<ArchiveFilament archive={{ filament_used_grams: 10, ams_grams: 42,
    consumption: [{ spool_id: 1, grams_used: 10, grams_recorded: 40 }] }} />)
  expect(container).toHaveTextContent('10.0g corrected amount')
  expect(container).toHaveTextContent('AMS reading 42.0g')
})
