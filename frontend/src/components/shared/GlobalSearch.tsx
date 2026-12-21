import { jobStatusLabel } from '../jobs/jobUtils'
import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect, useRef, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { Search, X, Package, ListTodo, Printer, Database } from 'lucide-react'
import { search, type SearchResponse } from '../../api'
import { useLicense } from '../../LicenseContext'
import { canAccessPage } from '../../permissions'

const resultGroups = [
  { key: 'orders', Icon: Package, color: '' },
  { key: 'products', Icon: Package, color: '' },
  { key: 'models', Icon: Package, color: 'text-blue-400' },
  { key: 'jobs', Icon: ListTodo, color: 'text-green-400' },
  { key: 'spools', Icon: Database, color: 'text-purple-400' },
  { key: 'printers', Icon: Printer, color: 'text-orange-400' },
] as const

function isComposing(event: KeyboardEvent) {
  return event.isComposing || event.keyCode === 229
}

interface HighlightProps {
  text: string
  query: string
}

function Highlight({ text, query }: HighlightProps) {
  if (!query || query.length < 2 || !text) return <>{text}</>
  const regex = new RegExp(`(${query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi')
  const parts = text.split(regex)
  return (
    <>
      {parts.map((part, i) =>
        regex.test(part)
          ? <mark key={i} className="bg-[var(--brand-primary)]/20 text-[var(--brand-primary)] rounded-sm px-0.5">{part}</mark>
          : <span key={i}>{part}</span>
      )}
    </>
  )
}

// Rendered twice (desktop header and MobileHeader): each instance needs its own ids so its
// label and results list stay associated with its own input.
export default function GlobalSearch({ id = 'global-search' }: { id?: string } = {}) {
  const { t } = useTranslation()
  const resultsId = `${id}-results`
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SearchResponse | null>(null)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [isOpen, setIsOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const containerRef = useRef<HTMLDivElement>(null)
  const navigate = useNavigate()
  const license = useLicense()

  const expanded = isOpen && query.length >= 2
  const groups = resultGroups.map(group => ({
    ...group,
    options: (results?.[group.key] ?? []).map(item => ({
      item, group: group.key, id: `${resultsId}-${group.key}-${item.id}`,
    })),
  }))
  const options = groups.flatMap(group => group.options)
  const activeOption = expanded ? options[activeIndex] : undefined

  useEffect(() => {
    if (activeOption) document.getElementById(activeOption.id)?.scrollIntoView?.({ block: 'nearest' })
  }, [activeOption?.id])

  // Close on click outside
  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false)
        setActiveIndex(-1)
      }
    }
    document.addEventListener('mousedown', handleClickOutside)
    return () => document.removeEventListener('mousedown', handleClickOutside)
  }, [])

  // Search shortcuts; slash must not interrupt typing in another editor.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (isComposing(e)) return
      const target = e.target instanceof HTMLElement ? e.target : null
      const editing = target?.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')
      const slash = e.key === '/' && !e.metaKey && !e.ctrlKey && !e.altKey && !editing
      if (((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') || slash) {
        e.preventDefault()
        inputRef.current?.focus()
        setIsOpen(true)
      }
      if (e.key === 'Escape') {
        setIsOpen(false)
        setQuery('')
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [])

  // Search on query change
  useEffect(() => {
    let active = true
    setResults(null)
    setActiveIndex(-1)
    setLoading(false)
    if (query.length < 2) {
      return () => { active = false }
    }
    const timer = setTimeout(async () => {
      setLoading(true)
      try {
        const data = await search.query(query)
        if (!active) return
        setResults({ ...data, orders: license.isPro && canAccessPage('jobs') ? (data.orders || []) : [], products: license.isPro && canAccessPage('models') ? (data.products || []) : [] })
      } catch (err) {
        if (active) console.error('Search failed:', err)
      } finally {
        if (active) setLoading(false)
      }
    }, 300)
    return () => { active = false; clearTimeout(timer) }
  }, [query, license.isPro])

  const handleSelect = ({ group, item }: typeof options[number]) => {
    setIsOpen(false)
    setQuery('')
    navigate(item.id ? `/${group}?highlight=${item.id}` : `/${group}`)
  }

  const handleInputKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (isComposing(e.nativeEvent)) {
      // Keep Escape with the input method so the phone header doesn't collapse.
      if (e.key === 'Escape') e.stopPropagation()
      return
    }
    if (!expanded) return
    if (e.key === 'Escape') {
      // Dismiss the list before the phone header handles Escape to collapse the field.
      e.stopPropagation()
      setIsOpen(false)
      setQuery('')
      return
    }
    if (!options.length || e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIndex(Math.min(activeIndex + 1, options.length - 1))
    } else if (e.key === 'ArrowUp' && activeIndex >= 0) {
      e.preventDefault()
      setActiveIndex(Math.max(0, activeIndex - 1))
    } else if (e.key === 'Enter' && activeOption) {
      e.preventDefault()
      handleSelect(activeOption)
    }
  }

  return (
    <div ref={containerRef} className="relative">
      {/* Search Input */}
      <div className="relative" role="search">
        <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)]" aria-hidden="true" />
        <label htmlFor={id} className="sr-only">{t('frame.search')}</label>
        <input
          id={id}
          ref={inputRef}
          type="text"
          value={query}
          onChange={(e) => { setQuery(e.target.value); setIsOpen(true) }}
          onKeyDown={handleInputKeyDown}
          onFocus={() => setIsOpen(true)}
          placeholder={t('frame.placeholder')}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={expanded}
          aria-activedescendant={activeOption?.id}
          aria-controls={resultsId}
          aria-haspopup="listbox"
          className="w-44 md:w-64 bg-transparent border-b border-[var(--brand-card-border)] rounded-none pl-9 pr-8 py-1.5 text-sm max-sm:text-base placeholder-farm-500 focus:outline-hidden focus:border-[var(--brand-primary)]"
        />
        {query && (
          <button
            onClick={() => { setQuery(''); setResults(null) }}
            className="field-action absolute right-2 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-secondary)]"
            aria-label={t('common.clear_search')}
          >
            <X size={14} />
          </button>
        )}
      </div>

      {/* Results Dropdown */}
      {expanded && (
        <div id={resultsId} role="listbox" aria-label={t('frame.results')} className="absolute top-full left-0 right-0 md:w-80 mt-2 bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md shadow-xl z-50 max-h-96 overflow-auto">
          {loading || options.length === 0 ? (
            <div role="status" className="p-4 text-center text-[var(--brand-text-muted)] text-sm">
              {loading ? t('frame.searching') : t('frame.no_results', { query })}
            </div>
          ) : (
            groups.map(({ key, Icon, color, options: rows }) => rows.length > 0 && (
              <div key={key} role="group" aria-labelledby={`${resultsId}-${key}-heading`}>
                <div id={`${resultsId}-${key}-heading`} aria-hidden="true" className="px-3 py-2 text-xs font-medium text-[var(--brand-text-muted)] bg-[var(--brand-surface)]">{t(`nav.${key}`)}</div>
                {rows.map(option => {
                  const { item } = option
                  const selected = option === activeOption
                  return (
                    <button
                      key={option.id}
                      id={option.id}
                      role="option"
                      tabIndex={-1}
                      aria-selected={selected}
                      aria-label={key === 'orders' || key === 'products' ? item.name : undefined}
                      onMouseDown={e => e.preventDefault()}
                      onMouseMove={() => setActiveIndex(options.indexOf(option))}
                      onClick={() => handleSelect(option)}
                      className={`w-full flex items-center gap-2 px-3 py-2 text-left text-sm ${selected ? 'bg-[var(--brand-surface)] ring-2 ring-inset ring-[var(--brand-primary)]' : ''}`}
                    >
                      <Icon size={14} className={color} />
                      <span className={key === 'jobs' ? 'truncate flex-1' : 'truncate'}><Highlight text={item.name} query={query} /></span>
                      {key === 'jobs' ? (
                        <span className={`text-xs px-1.5 py-0.5 rounded-lg ${
                          item.status === 'completed' ? 'bg-green-900/50 text-green-400' :
                          item.status === 'failed' ? 'bg-red-900/50 text-red-400' :
                          'bg-[var(--brand-surface)] text-[var(--brand-text-secondary)]'
                        }`}>{item.status && jobStatusLabel(item.status, t)}</span>
                      ) : item.qr_code && (
                        <span className="text-xs text-[var(--brand-text-muted)] ml-2"><Highlight text={item.qr_code} query={query} /></span>
                      )}
                    </button>
                  )
                })}
              </div>
            ))
          )}
        </div>
      )}
    </div>
  )
}
