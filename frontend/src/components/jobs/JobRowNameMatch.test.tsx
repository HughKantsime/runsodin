import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import JobRow, { JobCardList } from './JobRow'

it('shows a visible library name match on the Jobs row and phone card and clears it when null', () => {
  const client = new QueryClient()
  const actions = { onAction: vi.fn(), onToggleSelect: vi.fn() }
  const match = { file_id: 7, file_name: 'Bracket.3mf', model_id: 2, model_name: 'Bracket' }
  function layouts(name_match: typeof match | null) {
    const job = { id: 4, item_name: 'Printer start', status: 'completed', priority: 3, quantity: 1, name_match }
    return <QueryClientProvider client={client}><MemoryRouter>
      <table><tbody><JobRow job={job} isSelected={false} {...actions} /></tbody></table>
      <JobCardList jobs={[job]} isLoading={false} emptyText="" selectedIds={new Set()}
        onSelectAll={vi.fn()} allSelected={false} printers={[]} {...actions} />
    </MemoryRouter></QueryClientProvider>
  }

  const { rerender } = render(layouts(match))
  const row = screen.getByRole('row')
  const card = screen.getByTestId('job-card')
  const label = 'Matched to Bracket.3mf by name. ODIN did not see the file that printed.'
  expect(row).toHaveTextContent(label)
  expect(card).toHaveTextContent(label)
  rerender(layouts(null))
  expect(row).not.toHaveTextContent(/Matched to|Bracket.3mf/)
  expect(card).not.toHaveTextContent(/Matched to|Bracket.3mf/)
})
