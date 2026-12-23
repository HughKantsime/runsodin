import { useEffect, useRef, useCallback, useState } from 'react'
import { isActivePrintState } from '../utils/shared'
import { mergePrinter } from '../utils/printerLiveValues'
import type { Printer } from '../types/printer'
import { useQueryClient } from '@tanstack/react-query'

export const LIVE_PAUSED_AFTER_MS = 20000

function sendNotification(title, body) {
  if (!('Notification' in window) || Notification.permission !== 'granted') return
  if (document.visibilityState === 'visible') return
  new Notification(title, { body, icon: '/odin-icon-192.svg', tag: title })
}

/**
 * WebSocket hook for real-time O.D.I.N. updates.
 * 
 * Connects to /ws endpoint. On receiving events, updates React Query cache
 * directly so existing components re-render without polling.
 * 
 * Event types handled:
 * - printer_telemetry: updates printer data in cache
 * - job_started / job_completed: invalidates job queries
 * - alert_new: invalidates alert queries
 */
/** Wait before asking for a live-updates token again: 5 s, 10 s, 20 s, 40 s, then 60 s. */
export function tokenRetryDelayMs(failures: number): number {
  return Math.min(60000, 5000 * 2 ** Math.max(0, Math.min(failures, 10)))
}

export default function useWebSocket(displayRequest?: import('../api/display').DisplayRequest) {
  const queryClient = useQueryClient()
  const wsRef = useRef(null)
  const reconnectTimer = useRef(null)
  const lastConnectAttempt = useRef(0)
  const tokenFailures = useRef(0)
  const stopped = useRef(false)
  const [paused, setPaused] = useState(false)
  const pauseTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const startPauseTimer = useCallback(() => {
    clearTimeout(pauseTimer.current)
    pauseTimer.current = setTimeout(() => {
      if (!stopped.current) setPaused(true)
    }, LIVE_PAUSED_AFTER_MS)
  }, [])

  const inventoryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const silenceTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const refreshPrinters = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ['printers'] })
    queryClient.invalidateQueries({ queryKey: ['printer'] })
  }, [queryClient])

  const connect = useCallback(async () => {
    if (stopped.current) return
    // Don't reconnect too fast
    const now = Date.now()
    if (now - lastConnectAttempt.current < 3000) return
    lastConnectAttempt.current = now

    // Fetch a short-lived WS token (WebSocket connections can't send cookies/headers).
    // A missing token fails closed; the backend never accepts an anonymous socket.
    let wsToken = ''
    let signedOut = false
    try {
      const res = displayRequest ? await displayRequest('/auth/ws-token')
        : await fetch('/api/auth/ws-token', { method: 'POST', credentials: 'include' })
      if (res.ok) {
        const data = await res.json()
        wsToken = data.token || ''
      } else if (res.status === 401 || res.status === 403) {
        if (stopped.current) return
        const session = displayRequest ? await displayRequest('/auth/me') : await fetch('/api/auth/me', { credentials: 'include' })
        signedOut = session.status === 401 || session.status === 403
      }
    } catch {}
    if (stopped.current) return

    // Build WebSocket URL from current location
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    if (!wsToken) {
      // No token (rate limited, server restarting, network blip): try again later, backing
      // off from 5 s to 60 s, so the page gets its live updates back without a reload.
      // Stop only if /auth/me also refuses the session (401/403).
      if (!signedOut) {
        const delay = tokenRetryDelayMs(tokenFailures.current)
        tokenFailures.current += 1
        if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
        reconnectTimer.current = setTimeout(connect, delay)
      } else {
        clearTimeout(pauseTimer.current)
        setPaused(false)
      }
      return
    }
    tokenFailures.current = 0
    const tokenParam = `?token=${encodeURIComponent(wsToken)}`
    const url = `${proto}//${window.location.host}/ws${tokenParam}`

    try {
      const ws = new WebSocket(url)
      wsRef.current = ws
      let opened = false

      const reconnect = () => {
        // A previous effect's socket may close after its replacement has connected.
        if (wsRef.current !== ws) return
        clearTimeout(silenceTimer.current)
        // Disconnected — reconnecting in 5s
        wsRef.current = null
        if (stopped.current) return
        // Failed attempts belong to the same outage.
        if (opened) startPauseTimer()
        reconnectTimer.current = setTimeout(connect, 5000)
      }

      const recordMessage = () => {
        clearTimeout(silenceTimer.current)
        silenceTimer.current = setTimeout(() => {
          if (wsRef.current !== ws) return
          // A broken connection may never finish the browser's close handshake.
          reconnect()
          ws.close()
        }, 75000)
      }
      recordMessage()
      ws.onopen = () => {
        if (wsRef.current !== ws) return
        opened = true
        clearTimeout(pauseTimer.current)
        setPaused(false)
        recordMessage()
        refreshPrinters()
        if (reconnectTimer.current) {
          clearTimeout(reconnectTimer.current)
          reconnectTimer.current = null
        }
      }

      ws.onmessage = (event) => {
        if (wsRef.current !== ws) return
        recordMessage()
        if (event.data === 'pong') return
        try {
          const msg = JSON.parse(event.data)
          
          if (msg.type === 'ping') {
            ws.send('ping')
            return
          }

          const d = msg.data
          if (!d) return

          switch (msg.type) {
            case 'inventory.spool_created':
            case 'inventory.spool_updated':
            case 'inventory.spool_deleted':
            case 'inventory.filament_created':
            case 'inventory.filament_updated':
            case 'inventory.filament_deleted':
              clearTimeout(inventoryTimer.current)
              inventoryTimer.current = setTimeout(() => {
                queryClient.invalidateQueries({ queryKey: ['spools'] })
                queryClient.invalidateQueries({ queryKey: ['filaments'] })
              }, 500)
              break
            case 'printer_telemetry':
              const updatePrinter = (p: Printer) => {
                if (p.id !== d.printer_id) return p
                return mergePrinter(p, {
                  ...p,
                  bed_temp: d.bed_temp ?? p.bed_temp,
                  bed_target_temp: d.bed_target ?? p.bed_target_temp,
                  nozzle_temp: d.nozzle_temp ?? p.nozzle_temp,
                  nozzle_target_temp: d.nozzle_target ?? p.nozzle_target_temp,
                  gcode_state: d.state ?? p.gcode_state,
                  ...(p.last_print_outcome && isActivePrintState({ api_type: p.api_type, gcode_state: d.state, display_state: d.display_state })
                    && { last_print_outcome: null }),
                  ...(d.state != null && {
                    state_needs_attention: d.state_needs_attention,
                    display_state: d.display_state,
                  }),
                  ...(d.gcode_file != null && { gcode_file: d.gcode_file }),
                  ...(d.h2d_nozzles != null && { h2d_nozzles: d.h2d_nozzles }),
                  ...(d.external_spools != null && { external_spools: d.external_spools }),
                  ...('progress' in d && { mc_percent: d.progress }),
                  ...('remaining_min' in d && { mc_remaining_time: d.remaining_min }),
                  ...('current_layer' in d && { layer_num: d.current_layer }),
                  ...('total_layers' in d && { total_layer_num: d.total_layers }),
                  ...('speed_level' in d && { speed_level: d.speed_level }),
                  ...('speed_percent' in d && { speed_percent: d.speed_percent }),
                  telemetry_at: d.telemetry_at ?? null,
                  last_seen: d.telemetry_at ?? new Date().toISOString(),
                })
              }
              queryClient.setQueriesData<Printer[]>({ queryKey: ['printers'] }, old =>
                Array.isArray(old) ? old.map(updatePrinter) : old)
              queryClient.setQueriesData<Printer>({ queryKey: ['printer'] }, old =>
                old ? updatePrinter(old) : old)
              if (d.ams_drying_changed) refreshPrinters()
              // Update print jobs progress
              if ([d.progress, d.remaining_min, d.current_layer, d.total_layers].some(value => value != null)) {
                queryClient.setQueryData(['print-jobs'], (old) => {
                  if (!old || !Array.isArray(old)) return old
                  return old.map(j => {
                    if (j.printer_id !== d.printer_id || j.status !== 'running') return j
                    return {
                      ...j,
                      progress_percent: d.progress ?? j.progress_percent,
                      remaining_minutes: d.remaining_min ?? j.remaining_minutes,
                      current_layer: d.current_layer ?? j.current_layer,
                      total_layers: d.total_layers ?? j.total_layers,
                    }
                  })
                })
              }
              break

            case 'job_schedule_changed':
              queryClient.invalidateQueries({ queryKey: ['timeline'] })
              queryClient.invalidateQueries({ queryKey: ['jobs'] })
              break

            case 'job_started':
            case 'job_completed':
              // Refetch jobs and printers — state changed significantly
              queryClient.invalidateQueries({ queryKey: ['print-jobs'] })
              queryClient.invalidateQueries({ queryKey: ['jobs'] })
              queryClient.invalidateQueries({ queryKey: ['printers'] })
              queryClient.invalidateQueries({ queryKey: ['stats'] })
              break

            case 'restart_question_changed':
              queryClient.invalidateQueries({ queryKey: ['print-jobs'] })
              queryClient.invalidateQueries({ queryKey: ['dispatch-recovery', d.printer_id] })
              queryClient.invalidateQueries({ queryKey: ['alerts'] })
              queryClient.invalidateQueries({ queryKey: ['alert-summary'] })
              break

            case 'alert_new':
              if (d.restart_question_id) {
                queryClient.invalidateQueries({ queryKey: ['dispatch-recovery', d.printer_id] })
                queryClient.invalidateQueries({ queryKey: ['print-jobs'] })
              }
              window.dispatchEvent(new Event('odin:alerts-changed'))
              sendNotification(d.title || 'O.D.I.N. Alert', d.message || '')
              break

            case 'vision_detection':
              queryClient.invalidateQueries({ queryKey: ['vision-detections'] })
              queryClient.invalidateQueries({ queryKey: ['vision-stats'] })
              queryClient.invalidateQueries({ queryKey: ['alerts'] })
              sendNotification(
                'Vigil AI Detection',
                `${d.detection_type || 'Issue'} detected on Printer #${d.printer_id}`
              )
              break

            case 'job_dispatch_event':
              // Invalidate jobs on terminal dispatch statuses
              if (d.status === 'dispatched' || d.status === 'failed') {
                queryClient.invalidateQueries({ queryKey: ['jobs'] })
              }
              break
          }
        } catch (e) {
          // Ignore parse errors
        }
      }

      ws.onclose = reconnect

      ws.onerror = () => {
        // onclose will fire after this
        ws.close()
      }

    } catch (e) {
      console.error('[WS] Connection failed:', e)
      reconnectTimer.current = setTimeout(connect, 5000)
    }
  }, [queryClient, refreshPrinters, startPauseTimer, displayRequest])

  useEffect(() => {
    const refreshAlerts = () => {
      for (const key of ['alerts', 'alert-summary', 'dash-alert-summary', 'alert-summary-tv']) {
        queryClient.invalidateQueries({ queryKey: [key] })
      }
    }
    window.addEventListener('odin:alerts-changed', refreshAlerts)
    stopped.current = false
    startPauseTimer()
    connect()
    const onVisible = () => { if (document.visibilityState === 'visible') refreshPrinters() }
    window.addEventListener('online', refreshPrinters)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      clearTimeout(pauseTimer.current)
      clearTimeout(inventoryTimer.current)
      window.removeEventListener('odin:alerts-changed', refreshAlerts)
      window.removeEventListener('online', refreshPrinters)
      document.removeEventListener('visibilitychange', onVisible)
      clearTimeout(silenceTimer.current)
      stopped.current = true
      if (wsRef.current) {
        wsRef.current.close()
        wsRef.current = null
      }
      if (reconnectTimer.current) {
        clearTimeout(reconnectTimer.current)
      }
    }
  }, [connect, refreshPrinters, queryClient, startPauseTimer])

  return { paused }
}
