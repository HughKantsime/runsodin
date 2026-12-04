import { useEffect, useRef, type RefObject } from 'react'

const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

function visibleModal(element: Element) {
  if (element.closest('[hidden], [inert], [aria-hidden="true"]')) return false
  if (getComputedStyle(element).visibility !== 'visible') return false
  for (let node: Element | null = element; node; node = node.parentElement) {
    if (getComputedStyle(node).display === 'none') return false
  }
  return true
}

/**
 * Focus management for a modal dialog (WCAG 2.4.3): while `active`, focus moves
 * into the dialog, Tab and Shift+Tab stay inside it, Escape calls `onEscape`
 * (when given), and on deactivation focus returns to the element that had it.
 */
export function useDialogFocus(ref: RefObject<HTMLElement>, active: boolean, onEscape?: () => void) {
  const escapeRef = useRef(onEscape)
  useEffect(() => { escapeRef.current = onEscape }, [onEscape])

  useEffect(() => {
    if (!active) return
    const root = ref.current
    if (!root) return
    const wasVisible = visibleModal(root)
    const previous = wasVisible && document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (wasVisible) {
      const first = root.querySelector<HTMLElement>(FOCUSABLE)
      if (first) first.focus()
      else {
        if (!root.hasAttribute('tabindex')) root.setAttribute('tabindex', '-1')
        root.focus()
      }
    }

    const handleKey = (e: KeyboardEvent) => {
      // Only the innermost open dialog owns keyboard navigation.
      if (e.key !== 'Escape' && e.key !== 'Tab') return
      const dialogs = Array.from(document.querySelectorAll('[aria-modal="true"]')).filter(visibleModal)
      const owner = root.closest('[aria-modal="true"]')
      if (owner && owner !== dialogs[dialogs.length - 1]) return
      if (e.key === 'Escape' && escapeRef.current) {
        escapeRef.current()
        return
      }
      if (e.key !== 'Tab' || !ref.current) return
      const items = Array.from(ref.current.querySelectorAll<HTMLElement>(FOCUSABLE))
      if (items.length === 0) {
        e.preventDefault()
        return
      }
      const firstItem = items[0]
      const lastItem = items[items.length - 1]
      const inside = ref.current.contains(document.activeElement)
      if (e.shiftKey && (document.activeElement === firstItem || !inside)) {
        e.preventDefault()
        lastItem.focus()
      } else if (!e.shiftKey && (document.activeElement === lastItem || !inside)) {
        e.preventDefault()
        firstItem.focus()
      }
    }
    document.addEventListener('keydown', handleKey)
    return () => {
      document.removeEventListener('keydown', handleKey)
      if (previous && document.contains(previous)) previous.focus()
    }
  }, [active, ref])
}
