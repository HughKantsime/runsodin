import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { CameraFeed } from '../foundry/CameraView'
import CameraModal from './CameraModal'
import CameraPipPlayer from './CameraPipPlayer'
import Cameras from '../../pages/printers/Cameras'
import CameraDetail from '../../pages/printers/CameraDetail'
import TVDashboard from '../../pages/dashboard/TVDashboard'

const camera = { id: 9, name: 'Synthetic', camera_enabled: true, camera_url: 'auto', has_camera: true,
  display_order: 0, gcode_state: 'IDLE', nozzle_temp: null, bed_temp: null }
const stream = vi.hoisted(() => ({ status: 'mjpeg', fallback: true, videoRef: { current: null }, retry: vi.fn() }))
vi.mock('../../hooks/useWebRTC', () => ({ default: () => stream }))
vi.mock('../../hooks/useCameraList', () => ({ default: () => ({ ready: true, data: [camera] }) }))
const base = 'ODIN reached the camera, but it sent no picture.'
const message = base + " Check the printer's access code under Edit Printer."
const snapshots = 'Camera snapshots unavailable. Check the camera connection.'
const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
let state: string
let hint: string | undefined
let client: QueryClient
const health = vi.fn()
beforeEach(() => {
  vi.useFakeTimers()
  state = 'no_picture'
  hint = 'access_code'
  stream.status = 'mjpeg'
  stream.fallback = true
  client = new QueryClient({ defaultOptions: { queries: { enabled: false } } })
  client.setQueryData(['printers', 'active'], [camera])
  client.setQueryData(['alert-summary-tv'], { total: 0 })
  client.setQueryData(['vision-settings', 9], { enabled: false })
  health.mockClear()
  vi.stubGlobal('fetch', vi.fn(async url => {
    if (String(url).endsWith('/health')) health(url)
    return { ok: true, json: async () => ({ state, hint }) }
  }))
})
afterEach(() => { cleanup(); client.clear(); vi.unstubAllGlobals(); vi.useRealTimers() })

function show(view: React.ReactNode) {
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/cameras/9']}>
    <Routes><Route path="/cameras/:id" element={view} /></Routes>
  </MemoryRouter></QueryClientProvider>)
}

test.each([
  ['Foundry', <CameraFeed camera={camera} />],
  ['modal', <CameraModal printer={camera} onClose={vi.fn()} />],
  ['player', <CameraPipPlayer camera={camera} onClose={vi.fn()} />],
  ['card', <Cameras />],
  ['control room', <Cameras />],
  ['detail', <CameraDetail />],
  ['TV', <TVDashboard />],
] as const)('%s replaces the fallback error only for no_picture', async (name, view) => {
  show(view)
  if (name === 'control room') {
    fireEvent.load(document.querySelector('img')!) // The card stays mounted behind the control room.
    fireEvent.keyDown(window, { key: 'f' })
  }
  const root = name === 'control room' ? screen.getByRole('button', { name: 'Exit (Esc)' }).closest<HTMLElement>('.fixed')! : document.body
  const fail = () => fireEvent.error(root.querySelector('img')!)
  fail()
  fail()
  await advance(0)
  const original = name === 'Foundry' ? 'Camera unavailable. Check the camera connection.' : snapshots
  expect(within(root).getByText(message)).toBeVisible()
  expect(root).not.toHaveTextContent(original)
  if (name === 'Foundry') expect(screen.getByRole('button', { name: 'Retry camera' })).toBeVisible()
  for (state of ['blocked', 'unreachable', 'unknown', 'ok']) {
    await advance(10000)
    expect(root).toHaveTextContent(original)
    expect(root).not.toHaveTextContent(message)
  }
  fireEvent.load(root.querySelector('img')!)
  const calls = health.mock.calls.length
  await advance(20000)
  expect(health).toHaveBeenCalledTimes(calls)
})

test('the fallback shows only the advice for this camera', async () => {
  hint = undefined
  show(<CameraFeed camera={camera} />)
  fireEvent.error(document.querySelector('img')!)
  fireEvent.error(document.querySelector('img')!)
  await advance(0)
  expect(screen.getByText(base)).toBeVisible()
  hint = 'liveview'
  await advance(10000)
  expect(screen.getByText(message + ' Also check on the printer that live view over the local network is switched on.')).toBeVisible()
  hint = 'access_code'
  await advance(10000)
  expect(screen.getByText(message)).toBeVisible()
})

test('a loaded MJPEG stops health until the picture is lost', async () => {
  show(<CameraFeed camera={camera} />)
  fireEvent.load(document.querySelector('img')!)
  await advance(20000)
  expect(health).not.toHaveBeenCalled()
  fireEvent.error(screen.getByRole('img'))
  fireEvent.error(document.querySelector('img')!)
  await advance(0)
  expect(document.body).toHaveTextContent(message)
})

test.each([
  ['modal', <CameraModal printer={camera} onClose={vi.fn()} />, 'Connection lost'],
  ['player', <CameraPipPlayer camera={camera} onClose={vi.fn()} />, 'Stream unavailable'],
  ['control room', <Cameras />, 'Reconnecting...'],
] as const)('%s keeps the original error when health changes', async (name, view, original) => {
  stream.status = 'error'
  stream.fallback = false
  show(view)
  if (name === 'control room') fireEvent.keyDown(window, { key: 'f' })
  await advance(0)
  expect(document.body).toHaveTextContent(message)
  expect(document.body).not.toHaveTextContent(original)
  state = 'unknown'
  await advance(10000)
  expect(document.body).toHaveTextContent(original)
  expect(document.body).not.toHaveTextContent(message)
})
