import { expect, it } from 'vitest'
import { waitingLine } from './waitingLine'

it('names the circuit when visible and explains the wait without disclosing hidden names', () => {
  expect(waitingLine({ code: 'circuit_limit', circuit_name: 'West' })).toBe('Waiting for power: circuit West is at its limit.')
  expect(waitingLine({ code: 'circuit_limit' })).toBe('Waiting for power.')
})
