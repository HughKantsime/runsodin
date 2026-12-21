import { useTranslation } from '../../contexts/I18nContext'
import PageState from '../../components/ui/PageState'
import { brandingContrastWarnings } from "../../utils/contrast"
import { DEFAULT_SURFACE_COLORS } from "../../utils/brandingPalette"
import { useState, useEffect, useRef } from "react"
import { Palette, Upload, RotateCcw, Eye, Save, Image, Type, Paintbrush, Monitor, PanelLeft } from "lucide-react"
import { applyBrandingCSS, applyBrandingFavicon, brandingColors, onBrandFill, useBrandingUpdate } from '../../BrandingContext'
import { useClassicMode, useFjord } from '../../hooks/themePreferences'
import ConfirmModal from '../../components/shared/ConfirmModal'
import { Button, Input, Card, Select } from '../../components/ui'

const API_BASE = '/api'

// System fonts only - no external CDN calls, works airgapped/ITAR
// Each entry is [display name, font-family stack]
const DISPLAY_FONTS = [
  { name: "System Default", stack: "system-ui, -apple-system, sans-serif" },
  { name: "Inter", stack: "Inter, system-ui, sans-serif" },
  { name: "Roboto", stack: "Roboto, system-ui, sans-serif" },
  { name: "Montserrat", stack: "Montserrat, system-ui, sans-serif" },
  { name: "Poppins", stack: "Poppins, system-ui, sans-serif" },
  { name: "Raleway", stack: "Raleway, system-ui, sans-serif" },
  { name: "Nunito", stack: "Nunito, system-ui, sans-serif" },
  { name: "Space Grotesk", stack: "Space Grotesk, system-ui, sans-serif" },
  { name: "Outfit", stack: "Outfit, system-ui, sans-serif" },
  { name: "Urbanist", stack: "Urbanist, system-ui, sans-serif" },
  { name: "Oswald", stack: "Oswald, system-ui, sans-serif" },
  { name: "IBM Plex Sans", stack: "IBM Plex Sans, system-ui, sans-serif" },
  { name: "Helvetica", stack: "Helvetica Neue, Helvetica, Arial, sans-serif" },
  { name: "Arial", stack: "Arial, Helvetica, sans-serif" },
  { name: "Segoe UI", stack: "Segoe UI, Tahoma, Geneva, sans-serif" },
  { name: "San Francisco", stack: "-apple-system, BlinkMacSystemFont, sans-serif" },
  { name: "Trebuchet MS", stack: "Trebuchet MS, Lucida Grande, sans-serif" },
  { name: "Verdana", stack: "Verdana, Geneva, sans-serif" },
  { name: "Tahoma", stack: "Tahoma, Geneva, Verdana, sans-serif" },
  { name: "Lucida Grande", stack: "Lucida Grande, Lucida Sans, sans-serif" },
  { name: "Impact", stack: "Impact, Haettenschweiler, sans-serif" },
  { name: "Playfair Display", stack: "Playfair Display, Georgia, serif" },
  { name: "Lora", stack: "Lora, Georgia, serif" },
  { name: "Georgia", stack: "Georgia, Cambria, serif" },
  { name: "Palatino", stack: "Palatino Linotype, Palatino, Book Antiqua, serif" },
  { name: "Times New Roman", stack: "Times New Roman, Times, serif" },
  { name: "Garamond", stack: "Garamond, Baskerville, serif" },
  { name: "IBM Plex Mono", stack: "IBM Plex Mono, monospace" },
]

const BODY_FONTS = [
  { name: "System Default", stack: "system-ui, -apple-system, sans-serif" },
  { name: "Inter", stack: "Inter, system-ui, sans-serif" },
  { name: "Roboto", stack: "Roboto, system-ui, sans-serif" },
  { name: "Open Sans", stack: "Open Sans, system-ui, sans-serif" },
  { name: "Lato", stack: "Lato, system-ui, sans-serif" },
  { name: "Source Sans 3", stack: "Source Sans 3, system-ui, sans-serif" },
  { name: "DM Sans", stack: "DM Sans, system-ui, sans-serif" },
  { name: "Nunito", stack: "Nunito, system-ui, sans-serif" },
  { name: "Poppins", stack: "Poppins, system-ui, sans-serif" },
  { name: "IBM Plex Sans", stack: "IBM Plex Sans, system-ui, sans-serif" },
  { name: "Helvetica", stack: "Helvetica Neue, Helvetica, Arial, sans-serif" },
  { name: "Arial", stack: "Arial, Helvetica, sans-serif" },
  { name: "Segoe UI", stack: "Segoe UI, Tahoma, Geneva, sans-serif" },
  { name: "San Francisco", stack: "-apple-system, BlinkMacSystemFont, sans-serif" },
  { name: "Verdana", stack: "Verdana, Geneva, sans-serif" },
  { name: "Tahoma", stack: "Tahoma, Geneva, Verdana, sans-serif" },
  { name: "Trebuchet MS", stack: "Trebuchet MS, Lucida Grande, sans-serif" },
  { name: "Lucida Grande", stack: "Lucida Grande, Lucida Sans, sans-serif" },
  { name: "Merriweather", stack: "Merriweather, Georgia, serif" },
  { name: "Crimson Text", stack: "Crimson Text, Georgia, serif" },
  { name: "Source Serif 4", stack: "Source Serif 4, Georgia, serif" },
  { name: "Georgia", stack: "Georgia, Cambria, serif" },
  { name: "Palatino", stack: "Palatino Linotype, Palatino, Book Antiqua, serif" },
  { name: "Times New Roman", stack: "Times New Roman, Times, serif" },
]

const MONO_FONTS = [
  { name: "System Mono", stack: "ui-monospace, monospace" },
  { name: "JetBrains Mono", stack: "JetBrains Mono, monospace" },
  { name: "Fira Code", stack: "Fira Code, monospace" },
  { name: "Source Code Pro", stack: "Source Code Pro, monospace" },
  { name: "Space Mono", stack: "Space Mono, monospace" },
  { name: "Inconsolata", stack: "Inconsolata, monospace" },
  { name: "IBM Plex Mono", stack: "IBM Plex Mono, monospace" },
  { name: "Menlo", stack: "Menlo, Monaco, monospace" },
  { name: "Consolas", stack: "Consolas, Courier New, monospace" },
  { name: "Courier New", stack: "Courier New, Courier, monospace" },
  { name: "SF Mono", stack: "SFMono-Regular, Menlo, monospace" },
  { name: "Lucida Console", stack: "Lucida Console, Monaco, monospace" },
]

const DEFAULTS = {
  ...DEFAULT_SURFACE_COLORS,
  sidebar_bg: "#0a0c10",
  sidebar_border: "#1a2030",
  sidebar_text: "#8b95a8",
  sidebar_active_bg: "#1a203040",
  app_name: "O.D.I.N.",
  app_subtitle: "Scheduler",
  primary_color: "#d97706",
  accent_color: "#f59e0b",
  sidebar_active_text: "#f59e0b",
  font_display: "system-ui, -apple-system, sans-serif",
  font_body: "system-ui, -apple-system, sans-serif",
  font_mono: "ui-monospace, monospace",
  footer_text: "System Online",
  support_url: "",
}

function getAuthHeaders(contentType = 'application/json') {
  const headers = {}
  if (contentType) headers['Content-Type'] = contentType
  return headers
}

export default function Branding() {
  const { t } = useTranslation()
  const fjord = useFjord()
  const classicMode = useClassicMode()
  const updateConfirmedBranding = useBrandingUpdate()
  const [branding, setBranding] = useState(null)
  const [draft, setDraft] = useState(null)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState(null)
  const [activeTab, setActiveTab] = useState("identity")
  const [showResetConfirm, setShowResetConfirm] = useState(false)
  const logoInputRef = useRef(null)
  const faviconInputRef = useRef(null)

  const loadBranding = async () => {
    setError(null)
    try {
      const response = await fetch(`${API_BASE}/branding`)
      if (!response.ok) throw new Error("Branding request failed")
      const data = await response.json()
      setBranding({ ...DEFAULTS, ...data })
      setDraft({ ...DEFAULTS, ...data })
    } catch {
      setError(t('branding.failed_to_load_branding_config'))
    }
  }

  useEffect(() => { void loadBranding() }, [])

  const updateDraft = (field, value) => {
    setDraft(prev => ({ ...prev, [field]: value }))
    setSaved(false)
  }

  const handleSave = async () => {
    setSaving(true)
    setError(null)
    try {
      const res = await fetch(`${API_BASE}/branding`, {
        method: 'PUT',
        headers: getAuthHeaders(),
        credentials: 'include',
        body: JSON.stringify(draft)
      })
      if (!res.ok) throw new Error(t('archive.failed_to_save'))
      const data = await res.json()
      setBranding({ ...DEFAULTS, ...data })
      setDraft({ ...DEFAULTS, ...data })
      setSaved(true)
      applyBrandingCSS(data)
      document.title = data.app_subtitle ? `${data.app_name} ${data.app_subtitle}` : data.app_name
      updateConfirmedBranding(data)
      setTimeout(() => setSaved(false), 3000)
    } catch (err: any) {
      setError(err.message)
    } finally {
      setSaving(false)
    }
  }

  const handleReset = () => {
    setShowResetConfirm(true)
  }

  const doReset = () => {
    setDraft({ ...DEFAULTS, logo_url: draft?.logo_url, favicon_url: draft?.favicon_url })
    setSaved(false)
    setShowResetConfirm(false)
  }

  const handleRemoveFavicon = async () => {
    try {
      const res = await fetch(`${API_BASE}/branding/favicon`, {
        method: 'DELETE',
        headers: getAuthHeaders(null),
        credentials: 'include',
      })
      if (!res.ok) throw new Error(t('branding.remove_failed'))
      setBranding(prev => ({ ...prev, favicon_url: null }))
      setDraft(prev => ({ ...prev, favicon_url: null }))
      applyBrandingFavicon(null)
      updateConfirmedBranding({ favicon_url: null })
    } catch (err: any) {
      setError(err.message)
    }
  }

  const handleFileUpload = async (endpoint, e) => {
    const file = e.target.files[0]
    if (!file) return
    const formData = new FormData()
    formData.append("file", file)
    try {
      const res = await fetch(`${API_BASE}/branding/${endpoint}`, {
        method: 'POST',
        headers: getAuthHeaders(null),
        credentials: 'include',
        body: formData
      })
      if (!res.ok) throw new Error(t('upload.failed'))
      const data = await res.json()
      setBranding(prev => ({ ...prev, ...data }))
      setDraft(prev => ({ ...prev, ...data }))
      if (endpoint === "favicon") applyBrandingFavicon(data.favicon_url)
      updateConfirmedBranding(data)
    } catch (err: any) {
      setError(err.message)
    }
  }

  const handleRemoveLogo = async () => {
    try {
      const res = await fetch(`${API_BASE}/branding/logo`, {
        method: 'DELETE',
        headers: getAuthHeaders(null),
        credentials: 'include',
      })
      if (!res.ok) throw new Error(t('branding.remove_failed'))
      setBranding(prev => ({ ...prev, logo_url: null }))
      setDraft(prev => ({ ...prev, logo_url: null }))
      updateConfirmedBranding({ logo_url: null })
    } catch (err: any) {
      setError(err.message)
    }
  }

  if (!draft) {
    return (
      <div className="p-6 md:p-8">
        {error ? <PageState kind="error" role="alert">
          <p>{error}</p>
          <Button onClick={loadBranding}>{t('common.retry')}</Button>
        </PageState> : <PageState kind="loading" className="text-[var(--brand-text-secondary)]">{t('branding.loading_branding_configuration')}</PageState>}
      </div>
    )
  }

  const hasChanges = JSON.stringify(draft) !== JSON.stringify(branding)

  const colourName = (code: string) => {
    switch (code) {
      case 'text_primary': return t('branding.text_primary')
      case 'text_secondary': return t('branding.text_secondary')
      case 'text_muted': return t('branding.text_muted')
      case 'card_bg': return t('branding.card_bg')
      case 'content_bg': return t('branding.content_bg')
      case 'input_bg': return t('branding.input_bg')
      case 'sidebar_text': return t('branding.sidebar_text')
      case 'sidebar_bg': return t('branding.sidebar_bg')
      case 'sidebar_active_text': return t('branding.sidebar_active_text')
      case 'sidebar_active_bg': return t('branding.sidebar_active_bg')
      default: return code.replace(/_/g, ' ')
    }
  }
  const contrastWarnings = brandingContrastWarnings(draft)
  const previewInk = fjord && draft.primary_color ? { '--brand-on-primary': onBrandFill(draft.primary_color) } : {}
  // Classic light darkens a brand colour that white text cannot sit on (BrandingContext). Show that colour,
  // so the sample looks like the real button will.
  const previewFill = classicMode === 'light' && draft.primary_color
    ? brandingColors(draft, true, false)['--brand-primary'] : draft.primary_color
  // Real primary buttons use this ink in every theme (Button.tsx), so the preview does too.
  const previewText = 'text-[var(--brand-on-primary)]'

  const activeTabStyle = classicMode
    ? { backgroundColor: 'var(--brand-primary)', color: 'var(--brand-on-primary)' }
    : { backgroundColor: 'var(--brand-sidebar-active-bg)', color: 'var(--brand-accent)' }
  const tabs = [
    { id: "identity", label: t('branding.identity'), icon: Paintbrush },
    { id: "sidebar", label: t('branding.sidebar'), icon: PanelLeft },
    { id: "content", label: t('branding.content'), icon: Monitor },
    { id: "fonts", label: t('branding.typography'), icon: Type },
  ]

  return (
    <div className="p-6 md:p-8 max-w-7xl mx-auto">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between mb-8 gap-4">
        <div>
          <div className="flex items-center gap-3">
            <Palette className="text-[var(--brand-primary)]" size={24} />
            <div>
              <h1 className="text-xl md:text-2xl font-display font-bold">{t('branding.white_label_branding')}</h1>
              <p className="text-[var(--brand-text-muted)] text-sm mt-1">{t('branding.customize_every_aspect_of_your_deployment_s')}</p>
            </div>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <Button variant="secondary" icon={RotateCcw} onClick={handleReset}>
            {t('price.reset')}
          </Button>
          <Button
            variant={saved ? "success" : "primary"}
            icon={Save}
            loading={saving}
            disabled={!hasChanges}
            onClick={handleSave}
            style={
              !saved && hasChanges
                ? { backgroundColor: 'var(--brand-primary)', color: '#fff' }
                : undefined
            }
          >
            {saved ? t('general.saved') : t('filamentForm.save')}
          </Button>
        </div>
      </div>

      {error && (
        <div className="mb-6 p-4 bg-red-900/30 border border-red-700 rounded-md text-red-400 text-sm">
          {error}
        </div>
      )}

      {contrastWarnings.length > 0 && <div role="status" className="mb-6 p-4 rounded-md bg-[var(--brand-card-bg)] text-[var(--brand-text-primary)] text-sm">
        <p className="font-semibold">{t('branding.colour_contrast_warning_normal_text_needs_at')}</p>
        <p>{hasChanges ? t('branding.these_draft_colours_may_be_difficult_to') : t('branding.these_saved_colours_may_be_difficult_to')}</p>
        <ul className="list-disc pl-5">
          {contrastWarnings.map(({ text, background, ratio }) => <li key={`${text}-${background}`}>
            {t('branding.text_on_background_ratio_1', { text: colourName(text), background: colourName(background), ratio: ratio.toFixed(2) })}
          </li>)}
        </ul>
      </div>}

      <div className="grid grid-cols-1 xl:grid-cols-3 gap-8">
        {/* Settings Column */}
        <div className="xl:col-span-2 space-y-6">
          {/* Tabs */}
          <div className="flex gap-1 bg-[var(--brand-card-bg)] rounded-md p-1 border border-[var(--brand-card-border)]">
            {tabs.map(tab => (
              <button
                key={tab.id}
                aria-label={tab.label}
                onClick={() => setActiveTab(tab.id)}
                className="flex-1 flex items-center justify-center gap-2 px-4 py-2.5 rounded-md text-sm font-medium transition-colors"
                style={activeTab === tab.id ? activeTabStyle : { color: 'var(--brand-text-secondary)' }}
              >
                <tab.icon size={16} />
                <span className="hidden sm:inline">{tab.label}</span>
              </button>
            ))}
          </div>

          {/* Identity Tab */}
          {activeTab === "identity" && (
            <div className="space-y-6">
              <Section title={t('branding.app_identity')}>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <TextInput label={t('org.app_name')} value={draft.app_name} onChange={v => updateDraft("app_name", v)} placeholder="O.D.I.N." />
                  <TextInput label={t('branding.subtitle')} value={draft.app_subtitle} onChange={v => updateDraft("app_subtitle", v)} placeholder="Scheduler" />
                  <TextInput label={t('branding.footer_text')} value={draft.footer_text} onChange={v => updateDraft("footer_text", v)} placeholder="System Online" />
                  <TextInput label={t('branding.support_url')} value={draft.support_url || ""} onChange={v => updateDraft("support_url", v)} placeholder="https://support.example.com" type="url" />
                </div>
              </Section>

              <Section title={t('branding.brand_colors')}>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <ColorPicker label={t('theme.primary')} desc={t('branding.buttons_active_states')} value={draft.primary_color} onChange={v => updateDraft("primary_color", v)} />
                  <ColorPicker label={t('branding.accent')} desc={t('branding.highlights_hover_states')} value={draft.accent_color} onChange={v => updateDraft("accent_color", v)} />
                </div>
              </Section>

              <Section title={t('branding.logo_favicon')}>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                  <FileUpload
                    label={t('branding.brand_logo')}
                    preview={draft.logo_url}
                    previewClass="max-h-16"
                    accept="image/png,image/jpeg,image/svg+xml,image/webp"
                    hint={t('branding.png_jpeg_svg_or_webp')}
                    inputRef={logoInputRef}
                    onUpload={e => handleFileUpload("logo", e)}
                    onRemove={handleRemoveLogo}
                  />
                  <FileUpload
                    label={t('branding.favicon')}
                    preview={draft.favicon_url}
                    previewClass="w-8 h-8"
                    accept="image/png,image/x-icon,image/svg+xml,image/webp"
                    hint={t('branding.png_ico_svg_or_webp')}
                    inputRef={faviconInputRef}
                    onUpload={e => handleFileUpload("favicon", e)}
                    onRemove={handleRemoveFavicon}
                  />
                </div>
              </Section>
            </div>
          )}

          {/* Sidebar Tab */}
          {activeTab === "sidebar" && (
            <Section title={t('branding.sidebar_colors')}>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <ColorPicker label={t('branding.background')} desc={t('branding.sidebar_background')} value={draft.sidebar_bg} onChange={v => updateDraft("sidebar_bg", v)} />
                <ColorPicker label={t('branding.border')} desc={t('branding.dividers_and_separators')} value={draft.sidebar_border} onChange={v => updateDraft("sidebar_border", v)} />
                <ColorPicker label={t('labels.text')} desc={t('branding.inactive_nav_text')} value={draft.sidebar_text} onChange={v => updateDraft("sidebar_text", v)} />
                <ColorPicker label={t('branding.active_background')} desc={t('branding.selected_nav_item_bg')} value={draft.sidebar_active_bg} onChange={v => updateDraft("sidebar_active_bg", v)} />
                <ColorPicker label={t('branding.active_text')} desc={t('branding.selected_nav_item_text')} value={draft.sidebar_active_text} onChange={v => updateDraft("sidebar_active_text", v)} />
              </div>
            </Section>
          )}

          {/* Content Tab */}
          {activeTab === "content" && (
            <div className="space-y-6">
              <Section title={t('branding.page_colors')}>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <ColorPicker label={t('branding.content_background')} desc={t('branding.main_page_background')} value={draft.content_bg} onChange={v => updateDraft("content_bg", v)} />
                  <ColorPicker label={t('branding.card_background')} desc={t('branding.cards_and_panels')} value={draft.card_bg} onChange={v => updateDraft("card_bg", v)} />
                  <ColorPicker label={t('branding.card_border')} desc={t('branding.card_borders_and_dividers')} value={draft.card_border} onChange={v => updateDraft("card_border", v)} />
                </div>
              </Section>

              <Section title={t('branding.text_colors')}>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <ColorPicker label={t('branding.primary_text')} desc={t('branding.headings_and_body_text')} value={draft.text_primary} onChange={v => updateDraft("text_primary", v)} />
                  <ColorPicker label={t('branding.secondary_text')} desc={t('branding.labels_and_descriptions')} value={draft.text_secondary} onChange={v => updateDraft("text_secondary", v)} />
                  <ColorPicker label={t('branding.muted_text')} desc={t('branding.hints_and_placeholders')} value={draft.text_muted} onChange={v => updateDraft("text_muted", v)} />
                </div>
              </Section>

              <Section title={t('branding.input_colors')}>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                  <ColorPicker label={t('branding.input_background')} desc={t('branding.text_fields_and_selects')} value={draft.input_bg} onChange={v => updateDraft("input_bg", v)} />
                  <ColorPicker label={t('branding.input_border')} desc={t('branding.field_borders')} value={draft.input_border} onChange={v => updateDraft("input_border", v)} />
                </div>
              </Section>
            </div>
          )}

          {/* Typography Tab */}
          {activeTab === "fonts" && (
            <Section title={t('branding.font_families')}>
              <div className="space-y-4">
                <FontSelector
                  label={t('branding.display_font')}
                  desc={t('branding.used_for_headings_the_app_name_and')}
                  value={draft.font_display}
                  options={DISPLAY_FONTS}
                  onChange={v => updateDraft("font_display", v)}
                />
                <FontSelector
                  label={t('branding.body_font')}
                  desc={t('branding.used_for_all_body_text_labels_and')}
                  value={draft.font_body}
                  options={BODY_FONTS}
                  onChange={v => updateDraft("font_body", v)}
                />
                <FontSelector
                  label={t('branding.monospace_font')}
                  desc={t('branding.used_for_code_ids_technical_values')}
                  value={draft.font_mono}
                  options={MONO_FONTS}
                  onChange={v => updateDraft("font_mono", v)}
                />
              </div>

              {/* Font preview */}
              <div className="mt-6 bg-[var(--brand-input-bg)] rounded-md p-5 space-y-4">
                <p className="text-xs text-[var(--brand-text-muted)] uppercase tracking-wider mb-3">{t('branding.preview')}</p>
                <div style={{ fontFamily: draft.font_display }}>
                  <p className="text-2xl font-bold" style={{ color: draft.text_primary }}>
                    {t('branding.the_quick_brown_fox_jumps')}
                  </p>
                  <p className="text-lg font-semibold mt-1" style={{ color: draft.text_secondary }}>
                    {t('branding.display_font_2')}
                  </p>
                </div>
                <div style={{ fontFamily: draft.font_body }}>
                  <p className="text-sm" style={{ color: draft.text_primary }}>
                    Lorem ipsum dolor sit amet, consectetur adipiscing elit. Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. Ut enim ad minim veniam.
                  </p>
                  <p className="text-xs mt-1" style={{ color: draft.text_muted }}>
                    {t('branding.body_font_2')}
                  </p>
                </div>
                <div style={{ fontFamily: draft.font_mono }}>
                  <p className="text-sm" style={{ color: draft.accent_color }}>
                    const printer = await connect("192.168.1.100")
                  </p>
                  <p className="text-xs mt-1" style={{ color: draft.text_muted }}>
                    {t('branding.mono_font')}
                  </p>
                </div>
              </div>
            </Section>
          )}
        </div>

        {/* Live Preview Column */}
        <div className="space-y-6">
          <div className="bg-[var(--brand-card-bg)] rounded-md border border-[var(--brand-card-border)] p-6 sticky top-8">
            <h2 className="text-lg font-semibold text-[var(--brand-text-primary)] mb-4 flex items-center gap-2">
              <Eye size={18} style={{ color: 'var(--brand-accent)' }} />
              {t('branding.live_preview')}
            </h2>

            {/* Mini sidebar preview */}
            <div className="rounded-md overflow-hidden border" style={{ borderColor: draft.sidebar_border }}>
              {/* Header */}
              <div
                className="p-4 flex items-center gap-3"
                style={{
                  backgroundColor: draft.sidebar_bg,
                  borderBottom: `1px solid ${draft.sidebar_border}`,
                  fontFamily: draft.font_display
                }}
              >
                {draft.logo_url ? (
                  <img src={draft.logo_url} alt={t('branding.custom_logo')} className="h-6 object-contain" />
                ) : (
                  <div className="w-6 h-6 rounded-md" style={{ backgroundColor: draft.primary_color }} />
                )}
                <div>
                  <div className="text-sm font-bold" style={{ color: draft.text_primary }}>{draft.app_name}</div>
                  <div className="text-[10px]" style={{ color: draft.text_muted }}>{draft.app_subtitle}</div>
                </div>
              </div>

              {/* Nav items */}
              <div className="p-2 space-y-1" style={{
                backgroundColor: draft.sidebar_bg,
                fontFamily: draft.font_body
              }}>
                <div
                  className="flex items-center gap-2 px-3 py-2 rounded-md text-xs"
                  style={{ backgroundColor: draft.sidebar_active_bg }}
                >
                  <div className="w-3 h-3 rounded-sm" style={{ backgroundColor: draft.sidebar_active_text }} />
                  <span style={{ color: draft.sidebar_active_text }}>{t('nav.dashboard')}</span>
                </div>
                {[['printers', t('nav.printers')], ['jobs', t('nav.jobs')], ['spools', t('nav.spools')]].map(([id, item]) => (
                  <div key={id} className="flex items-center gap-2 px-3 py-2 rounded-md text-xs" style={{ color: draft.sidebar_text }}>
                    <div className="w-3 h-3 rounded-sm" style={{ backgroundColor: draft.sidebar_text, opacity: 0.5 }} />
                    <span>{item}</span>
                  </div>
                ))}
              </div>

              {/* Footer */}
              <div
                className="px-4 py-3 text-[10px] flex items-center gap-2"
                style={{
                  backgroundColor: draft.sidebar_bg,
                  borderTop: `1px solid ${draft.sidebar_border}`,
                  color: draft.text_muted,
                }}
              >
                <div className="w-2 h-2 rounded-full bg-green-500" />
                {draft.footer_text}
              </div>
            </div>

            {/* Content area preview */}
            <div className="mt-4">
              <p className="text-xs text-[var(--brand-text-muted)] mb-2">{t('branding.content_area')}</p>
              <div className="rounded-md p-3 space-y-2" style={{
                backgroundColor: draft.content_bg,
                border: `1px solid ${draft.card_border}`,
                fontFamily: draft.font_body
              }}>
                <div className="rounded-md p-3" style={{ backgroundColor: draft.card_bg, border: `1px solid ${draft.card_border}` }}>
                  <p className="text-xs font-semibold" style={{ color: draft.text_primary, fontFamily: draft.font_display }}>
                    {t('branding.active_printers')}
                  </p>
                  <p className="text-[10px] mt-0.5" style={{ color: draft.text_secondary }}>{t('branding.3_of_5_online')}</p>
                  <div className="flex gap-2 mt-2">
                    <div className={`flex-1 h-6 rounded-md text-[10px] flex items-center justify-center font-medium ${previewText}`} style={{ backgroundColor: previewFill, ...previewInk }}>
                      {t('branding.start_job')}
                    </div>
                    <div className="flex-1 h-6 rounded-md text-[10px] flex items-center justify-center" style={{ backgroundColor: draft.input_bg, border: `1px solid ${draft.input_border}`, color: draft.text_secondary }}>
                      {t('nav.settings')}
                    </div>
                  </div>
                </div>
                <div className="rounded-md px-3 py-2 text-[10px]" style={{ backgroundColor: draft.input_bg, border: `1px solid ${draft.input_border}`, color: draft.text_muted, fontFamily: `'${draft.font_mono}', monospace` }}>
                  printer.status = "idle"
                </div>
              </div>
            </div>

            {/* Login preview */}
            <div className="mt-4">
              <p className="text-xs text-[var(--brand-text-muted)] mb-2">{t('branding.login_screen')}</p>
              <div className="rounded-md p-4" style={{ backgroundColor: draft.content_bg, border: `1px solid ${draft.card_border}` }}>
                <div className="text-center mb-3" style={{ fontFamily: draft.font_display }}>
                  {draft.logo_url ? (
                    <img src={draft.logo_url} alt={t('branding.custom_logo')} className="h-8 mx-auto mb-1" />
                  ) : (
                    <div className="text-lg font-bold" style={{ color: draft.accent_color }}>
                      {draft.app_name.toUpperCase()}
                    </div>
                  )}
                  <div className="text-[10px]" style={{ color: draft.text_muted }}>{draft.app_subtitle}</div>
                </div>
                <div className="space-y-2">
                  <div className="h-7 rounded-md" style={{ backgroundColor: draft.input_bg, border: `1px solid ${draft.input_border}` }} />
                  <div className="h-7 rounded-md" style={{ backgroundColor: draft.input_bg, border: `1px solid ${draft.input_border}` }} />
                  <div className={`h-7 rounded-md text-[10px] ${previewText} font-medium flex items-center justify-center`} style={{ backgroundColor: previewFill, ...previewInk }}>
                    {t('login.title')}
                  </div>
                </div>
              </div>
            </div>

            {/* Palette swatch */}
            <div className="mt-4">
              <p className="text-xs text-[var(--brand-text-muted)] mb-2">{t('branding.active_palette')}</p>
              <div className="grid grid-cols-4 gap-1.5">
                {[
                  { id: 'primary_color', c: draft.primary_color, l: t('theme.primary') },
                  { id: 'accent_color', c: draft.accent_color, l: t('branding.accent') },
                  { id: 'sidebar_bg', c: draft.sidebar_bg, l: t('branding.sidebar') },
                  { id: 'content_bg', c: draft.content_bg, l: t('branding.content') },
                  { id: 'card_bg', c: draft.card_bg, l: t('branding.card') },
                  { id: 'input_bg', c: draft.input_bg, l: t('branding.input') },
                  { id: 'text_primary', c: draft.text_primary, l: t('labels.text') },
                  { id: 'text_muted', c: draft.text_muted, l: t('branding.muted') },
                ].map(({ id, c, l }) => (
                  <div key={id} className="text-center">
                    <div className="h-6 rounded-md border border-[var(--brand-card-border)]" style={{ backgroundColor: c }} />
                    <p className="text-[8px] text-[var(--brand-text-muted)] mt-0.5">{l}</p>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </div>
      </div>

      <ConfirmModal
        open={showResetConfirm}
        onConfirm={doReset}
        onCancel={() => setShowResetConfirm(false)}
        title={t('branding.reset_branding')}
        message={t('branding.reset_all_colors_and_text_to_factory')}
        confirmText={t('permissions.reset_to_defaults_2')}
        confirmVariant="danger"
      />
    </div>
  )
}

// ============== Sub-components ==============

function Section({ title, children }) {
  return (
    <Card padding="lg">
      <h2 className="text-lg font-semibold text-[var(--brand-text-primary)] mb-4">{title}</h2>
      {children}
    </Card>
  )
}

function TextInput({ label, value, onChange, placeholder, type = "text" }) {
  return (
    <Input
      label={label}
      type={type}
      value={value}
      onChange={e => onChange(e.target.value)}
      placeholder={placeholder}
    />
  )
}

function ColorPicker({ label, desc, value, onChange }) {
  const { t } = useTranslation()
  return (
    <div className="flex items-center gap-4 bg-[var(--brand-input-bg)] rounded-md p-3">
      <input aria-label={t('branding.label_color', { label })}
        type="color"
        value={value}
        onChange={e => onChange(e.target.value)}
        className="w-10 h-10 rounded-md cursor-pointer border-2 border-[var(--brand-card-border)] bg-transparent shrink-0"
        style={{ padding: 0 }}
      />
      <div className="flex-1 min-w-0">
        <div className="text-sm text-[var(--brand-text-primary)] font-medium">{label}</div>
        <div className="text-xs text-[var(--brand-text-muted)]">{desc}</div>
      </div>
      <input aria-label={t('branding.label_hex_value', { label })}
        type="text"
        value={value}
        onChange={e => onChange(e.target.value)}
        className="w-20 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md px-2 py-1 text-xs text-[var(--brand-text-secondary)] font-mono text-center"
        maxLength={7}
      />
    </div>
  )
}

function FontSelector({ label, desc, value, options, onChange }) {
  const { t } = useTranslation()
  return (
    <div className="bg-[var(--brand-input-bg)] rounded-md p-4">
      <div className="flex items-start justify-between mb-3">
        <div>
          <div className="text-sm text-[var(--brand-text-primary)] font-medium">{label}</div>
          <div className="text-xs text-[var(--brand-text-muted)]">{desc}</div>
        </div>
      </div>
      <Select aria-label={label}
        value={value}
        onChange={e => onChange(e.target.value)}
        className="bg-[var(--brand-card-bg)] cursor-pointer"
        style={{ fontFamily: value }}
      >
        {options.map(font => (
          <option key={font.name} value={font.stack} style={{ fontFamily: font.stack }}>
            {font.name === 'System Default' ? t('branding.system_default') : font.name === 'System Mono' ? t('branding.system_mono') : font.name}
          </option>
        ))}
      </Select>
      <div className="mt-2 text-lg" style={{ fontFamily: value, color: "var(--brand-text-primary)" }}>
        Aa Bb Cc 0123456789
      </div>
    </div>
  )
}

function FileUpload({ label, preview, previewClass, accept, hint, inputRef, onUpload, onRemove }) {
  const { t } = useTranslation()
  return (
    <div>
      <label className="block text-sm text-[var(--brand-text-secondary)] mb-2">{label}</label>
      <div className="border-2 border-dashed border-[var(--brand-card-border)] rounded-md p-6 text-center hover:border-[var(--brand-card-border)] transition-colors">
        {preview ? (
          <div className="space-y-3">
            <img src={preview} alt={label} className={`mx-auto object-contain ${previewClass}`} />
            <div className="flex items-center justify-center gap-2">
              <button onClick={() => inputRef.current?.click()} className="text-xs" style={{ color: 'var(--brand-accent)' }}>{t('setupPrinter.replace')}</button>
              {onRemove && (
                <>
                  <span className="text-[var(--brand-text-muted)]">|</span>
                  <button onClick={onRemove} className="text-xs text-red-400 hover:text-red-300">{t('common.remove')}</button>
                </>
              )}
            </div>
          </div>
        ) : (
          <button onClick={() => inputRef.current?.click()} className="space-y-2 w-full">
            <Image size={32} className="mx-auto text-[var(--brand-text-muted)]" />
            <p className="text-sm text-[var(--brand-text-secondary)]">{t('branding.click_to_upload')}</p>
            <p className="text-xs text-[var(--brand-text-muted)]">{hint}</p>
          </button>
        )}
        <input ref={inputRef} type="file" accept={accept} onChange={onUpload} className="hidden" />
      </div>
    </div>
  )
}
