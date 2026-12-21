import { useSyncExternalStore } from 'react'
import { alerts } from '../api'

// The desktop and mobile bells, sidebar and history share one poll and one snapshot.
const listeners = new Set<() => void>()
let count = 0
let generation = 0
let timer: ReturnType<typeof setInterval>

async function refresh() {
  const request = ++generation
  try {
    const data = await alerts.unreadCount()
    if (request !== generation) return
    count = data.unread_count
    listeners.forEach(notify => notify())
  } catch {
    // Keep the last confirmed count until the next poll.
  }
}

function subscribe(notify: () => void) {
  listeners.add(notify)
  if (listeners.size === 1) {
    // Strict Mode can discard the first subscription before the mount completes.
    const subscribed = generation
    queueMicrotask(() => { if (generation === subscribed) void refresh() })
    timer = setInterval(refresh, 10000)
    window.addEventListener('odin:alerts-changed', refresh)
  }
  return () => {
    listeners.delete(notify)
    if (!listeners.size) {
      generation++
      count = 0
      clearInterval(timer)
      window.removeEventListener('odin:alerts-changed', refresh)
    }
  }
}

export default function useUnreadAlerts() {
  return useSyncExternalStore(subscribe, () => count)
}
