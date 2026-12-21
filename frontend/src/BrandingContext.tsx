import { auth } from './api/auth'
import { contrastRatio } from "./utils/contrast"
import { DEFAULT_SURFACE_COLORS } from "./utils/brandingPalette"
import { createContext, useContext, useState, useEffect, useLayoutEffect, useRef, useCallback, useMemo } from "react"

const API_BASE = '/api'

// Default surfaces match the warm stock backend palette.
const DEFAULT_BRANDING = {
  ...DEFAULT_SURFACE_COLORS,
  sidebar_bg: "#0a0c10",
  sidebar_border: "#1a2030",
  sidebar_text: "#8b95a8",
  sidebar_active_bg: "#1a203040",
  app_name: "O.D.I.N.",
  app_subtitle: "Print Farm Management",
  // Colors
  // Same values as the server's defaults (backend branding.AMBER_DEFAULTS): no colour jump on load.
  primary_color: "#dc9a3e",
  accent_color: "#e3a04a",
  sidebar_active_text: "#dc9a3e",
  // Fonts
  font_display: "system-ui, -apple-system, sans-serif",
  font_body: "system-ui, -apple-system, sans-serif",
  font_mono: "ui-monospace, monospace",
  // Assets
  logo_url: null,
  favicon_url: null,
  footer_text: "System Online",
  support_url: null,
}

/**
 * Lazy-load optional branding fonts (Inter, JetBrains Mono, Space Grotesk).
 * These are available as branding options but not used in the default theme,
 * so we only load them when the branding config actually references them.
 */
const loadedFonts = new Set()
function loadBrandingFonts(b) {
  const allFontValues = [b.font_display, b.font_body, b.font_mono].join(' ')

  if (allFontValues.includes('Inter') && !loadedFonts.has('inter')) {
    loadedFonts.add('inter')
    import('@fontsource/inter/400.css')
    import('@fontsource/inter/500.css')
    import('@fontsource/inter/600.css')
    import('@fontsource/inter/700.css')
  }
  if (allFontValues.includes('JetBrains Mono') && !loadedFonts.has('jetbrains-mono')) {
    loadedFonts.add('jetbrains-mono')
    import('@fontsource/jetbrains-mono/400.css')
    import('@fontsource/jetbrains-mono/500.css')
  }
  if (allFontValues.includes('Space Grotesk') && !loadedFonts.has('space-grotesk')) {
    loadedFonts.add('space-grotesk')
    import('@fontsource/space-grotesk/500.css')
    import('@fontsource/space-grotesk/600.css')
    import('@fontsource/space-grotesk/700.css')
  }
}

const BrandingContext = createContext({ ...DEFAULT_BRANDING, brandingResolved: true })
const BrandingUpdateContext = createContext<(patch: any) => void>(() => {})

// The app supplies the resolved session and licence. A standalone provider can
// still resolve its own branding without granting access to protected pages.
async function organizationBranding(groupId: number | null | undefined, licensed: boolean | undefined, signal: AbortSignal) {
  if (licensed === false) return {}
  const org = groupId === undefined ? (await auth.me())?.group_id : groupId
  if (!org || signal.aborted) return {}
  if (licensed === undefined) {
    const response = await fetch(`${API_BASE}/license`, { credentials: 'include', signal })
    const license = response.ok ? await response.json() : null
    licensed = Array.isArray(license?.features) && license.features.includes('branding')
  }
  if (!licensed || signal.aborted) return {}
  const response = await fetch(`${API_BASE}/orgs/${org}/settings`, { credentials: 'include', signal })
  if (!response.ok) return {}
  const settings = await response.json()
  const overlay: Record<string, string> = {}
  if (settings.branding_app_name) overlay.app_name = settings.branding_app_name
  if (settings.branding_logo_url) overlay.logo_url = settings.branding_logo_url
  return overlay
}

export function BrandingProvider({ children, pending = false, principalId, groupId, licensed }: {
  children: React.ReactNode
  pending?: boolean
  principalId?: number
  groupId?: number | null
  licensed?: boolean
}) {
  const session = useMemo(() => ({ principalId, groupId, licensed, pending }), [principalId, groupId, licensed, pending])
  const [brandingResolved, setBrandingResolved] = useState(false)
  const [loaded, setLoaded] = useState<{
    session: typeof session
    global: Partial<typeof DEFAULT_BRANDING>
    overlay: Record<string, string>
  } | null>(null)
  const [confirmedPatch, setConfirmedPatch] = useState({})
  const updateConfirmedBranding = useCallback((patch) => {
    setConfirmedPatch(previous => ({ ...previous, ...patch }))
  }, [])

  // Never render the previous session's overlay while the next settings load.
  const lostLicense = loaded?.session.licensed === true && licensed === false
  const branding = useMemo(() => lostLicense ? DEFAULT_BRANDING : ({
    ...DEFAULT_BRANDING, ...loaded?.global, ...confirmedPatch,
    ...(loaded?.session === session ? loaded.overlay : {}),
  }), [lostLicense, loaded, confirmedPatch, session])

  useLayoutEffect(() => {
    if (!brandingResolved && !Object.keys(confirmedPatch).length) return
    loadBrandingFonts(branding)
    applyBrandingCSS(branding)
    applyBrandingMeta(branding)
  }, [branding, brandingResolved, confirmedPatch])

  const globalRequest = useRef<Promise<Partial<typeof DEFAULT_BRANDING>> | null>(null)
  useEffect(() => {
    // The server also gates global customizations. Re-read its effective settings
    // after a downgrade, discarding any confirmed edits from the licensed session.
    if (lostLicense) {
      globalRequest.current = null
      setLoaded(null)
      setConfirmedPatch({})
      return
    }
    const controller = new AbortController()
    const { signal } = controller
    const { pending, groupId, licensed } = session
    if (!globalRequest.current) {
      globalRequest.current = fetch(`${API_BASE}/branding`).then(res => {
        if (!res.ok) throw new Error("Branding fetch failed")
        return res.json()
      }).catch(error => {
        globalRequest.current = null
        throw error
      })
    }
    globalRequest.current
      .then(async (data) => {
        if (signal.aborted || pending) return
        const overlay = await organizationBranding(groupId, licensed, signal).catch(() => ({}))
        if (signal.aborted) return
        setLoaded({ session, global: data, overlay })
      })
      .catch(() => { /* Keep defaults and confirmed updates until the next session. */ })
      .finally(() => { if (!signal.aborted && !pending) setBrandingResolved(true) })
    return () => controller.abort()
  }, [session, lostLicense])

  // Re-apply branding when theme toggles (html.light class changes)
  useEffect(() => {
    const observer = new MutationObserver(() => {
      applyBrandingCSS(branding)
    })
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class", "data-theme-family", "data-user-accent"],
    })
    return () => observer.disconnect()
  }, [branding])

  const value = useMemo(() => ({
    ...branding,
    // Withhold the initial stock name; an explicitly confirmed name remains visible.
    app_name: brandingResolved || 'app_name' in confirmedPatch ? branding.app_name : '',
    brandingResolved,
  }), [branding, brandingResolved, confirmedPatch])

  return (
    <BrandingContext.Provider value={value}>
      <BrandingUpdateContext.Provider value={updateConfirmedBranding}>
        {children}
      </BrandingUpdateContext.Provider>
    </BrandingContext.Provider>
  )
}

export function useBrandingUpdate() {
  return useContext(BrandingUpdateContext)
}

export function useBranding() {
  return useContext(BrandingContext)
}

function darkenHex(hex, amount) {
  const r = Math.max(0, parseInt(hex.slice(1, 3), 16) - amount)
  const g = Math.max(0, parseInt(hex.slice(3, 5), 16) - amount)
  const b = Math.max(0, parseInt(hex.slice(5, 7), 16) - amount)
  return `#${r.toString(16).padStart(2, '0')}${g.toString(16).padStart(2, '0')}${b.toString(16).padStart(2, '0')}`
}

/**
 * Darken a hex color until it has at least `minRatio` contrast against white.
 */
function ensureContrast(hex, minRatio = 4.5) {
  let color = hex
  for (let i = 0; i < 20; i++) {
    if (contrastRatio(color, "#ffffff") >= minRatio) return color
    color = darkenHex(color, 15)
  }
  return color
}

// Mid-tone custom fills can miss AA against both white and the Fjord near-black.
export function onBrandFill(fill: string) {
  const hex = fill.replace(/^#([a-f\d])([a-f\d])([a-f\d])$/i, '#$1$1$2$2$3$3')
  const text = contrastRatio(hex, '#ffffff') >= contrastRatio(hex, '#1d1d1f') ? '#ffffff' : '#1d1d1f'
  return contrastRatio(hex, text) >= 4.5 ? text : '#000000'
}

/** Stock server colors are defaults, not operator overrides of a selected family. */
export function brandingColors(b, isLight: boolean, isFjord: boolean, userAccent?: string) {
  const primary = isFjord && b.primary_color?.toLowerCase() === DEFAULT_BRANDING.primary_color
    ? undefined : isLight ? ensureContrast(b.primary_color) : b.primary_color
  const accent = userAccent || (isFjord && b.accent_color?.toLowerCase() === DEFAULT_BRANDING.accent_color ? undefined : b.accent_color)
  return {
    '--brand-primary': primary,
    '--brand-accent': accent,
    '--fjord-on-accent': isFjord && accent
      ? onBrandFill(accent) : undefined,
    // Custom primary colors need readable button text in Fjord too.
    '--brand-on-primary': isFjord && primary
      ? onBrandFill(primary) : undefined,
  }
}

/**
 * Inject CSS custom properties onto :root.
 * Every branded surface reads from these vars so changing
 * them here re-themes the entire app instantly.
 *
 * In light and high-contrast modes, only theme-neutral properties (fonts, primary/accent)
 * are applied as inline styles. Surface colors (backgrounds, text, inputs)
 * are left to the html.light CSS block in index.css, which would otherwise
 * be clobbered by inline style specificity.
 */
export function applyBrandingCSS(b) {
  const root = document.documentElement
  const isLight = root.classList.contains("light")

  const isFjord = root.dataset.themeFamily === 'fjord' && !root.classList.contains('high-contrast')
  const colors = brandingColors(b, isLight, isFjord, root.dataset.userAccent)
  for (const [key, value] of Object.entries(colors)) {
    if (value) root.style.setProperty(key, value)
    else root.style.removeProperty(key)
  }

  // Fonts — always apply
  root.style.setProperty("--brand-font-display", b.font_display)
  root.style.setProperty("--brand-font-body", b.font_body)
  root.style.setProperty("--brand-font-mono", b.font_mono)

  if (isLight || root.classList.contains("high-contrast")) {
    // Let the selected accessible theme control text and surfaces, including
    // after a confirmed branding save. Dark mode restores the saved palette.
    const surfaceVars = [
      "--brand-sidebar-bg", "--brand-sidebar-border", "--brand-sidebar-text",
      "--brand-sidebar-active-bg", "--brand-sidebar-active-text",
      "--brand-content-bg", "--brand-card-bg", "--brand-card-border",
      "--brand-text-primary", "--brand-text-secondary", "--brand-text-muted",
      "--brand-input-bg", "--brand-input-border",
    ]
    surfaceVars.forEach(v => root.style.removeProperty(v))
  } else {
    // Dark mode — apply all surface properties inline
    root.style.setProperty("--brand-sidebar-bg", b.sidebar_bg)
    root.style.setProperty("--brand-sidebar-border", b.sidebar_border)
    root.style.setProperty("--brand-sidebar-text", b.sidebar_text)
    root.style.setProperty("--brand-sidebar-active-bg", b.sidebar_active_bg)
    if (!isFjord || b.sidebar_active_text?.toLowerCase() !== DEFAULT_BRANDING.sidebar_active_text) {
      root.style.setProperty("--brand-sidebar-active-text", b.sidebar_active_text)
    } else root.style.removeProperty("--brand-sidebar-active-text")
    root.style.setProperty("--brand-content-bg", b.content_bg)
    root.style.setProperty("--brand-card-bg", b.card_bg)
    root.style.setProperty("--brand-card-border", b.card_border)
    root.style.setProperty("--brand-text-primary", b.text_primary)
    root.style.setProperty("--brand-text-secondary", b.text_secondary)
    root.style.setProperty("--brand-text-muted", b.text_muted)
    root.style.setProperty("--brand-input-bg", b.input_bg)
    root.style.setProperty("--brand-input-border", b.input_border)
  }
}



/**
 * Update document title and favicon.
 */
function applyBrandingMeta(b) {
  if (b.app_name) {
    document.title = b.app_subtitle
      ? `${b.app_name} ${b.app_subtitle}`
      : b.app_name
  }

  applyBrandingFavicon(b.favicon_url, !b.logo_url && b.app_name === DEFAULT_BRANDING.app_name)

}

export function applyBrandingFavicon(url: string | null, stockBranding = true) {
  let links = [...document.querySelectorAll<HTMLLinkElement>("link[rel~='icon']")]
  if (!links.length) {
    const link = document.createElement("link")
    link.rel = "icon"
    document.head.appendChild(link)
    links = [link]
  }
  // Update every candidate, including the PNG fallback, so browsers cannot retain an ODIN icon.
  for (const link of links) {
    link.removeAttribute("type")
    link.removeAttribute("sizes")
    link.href = url || (stockBranding
      ? (link.relList.contains('alternate') ? '/favicon-32.png' : '/favicon.svg')
      : '/favicon-neutral.svg')
  }
}

export default BrandingContext
