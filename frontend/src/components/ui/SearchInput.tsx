import { useTranslation } from '../../contexts/I18nContext'
import { useFoundry } from '../../hooks/themePreferences'
import { type ChangeEvent, type InputHTMLAttributes } from 'react'
import { Search, X } from 'lucide-react'
import clsx from 'clsx'

interface SearchInputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'onChange'> {
  value: string
  onChange: (e: ChangeEvent<HTMLInputElement> | { target: { value: string } }) => void
  clearLabel?: string
  placeholder?: string
  className?: string
}

export default function SearchInput({
  value,
  onChange,
  placeholder: prompt,
  clearLabel: clear,
  className,
  ...rest
}: SearchInputProps) {
  const { t } = useTranslation()
  const placeholder = prompt === undefined ? t('setupPrinter.search') : prompt
  const clearLabel = clear === undefined ? t('common.clear_search') : clear
  const foundry = useFoundry()
  return (
    <div data-foundry-ui={foundry ? 'search' : undefined} className={clsx('relative', className)}>
      <Search
        size={16}
        className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--brand-text-muted)]"
        aria-hidden="true"
      />
      <input
        type="text"
        value={value}
        onChange={onChange}
        placeholder={placeholder}
        // The placeholder is the visible prompt; it doubles as the accessible name unless one is given.
        aria-label={placeholder.replace(/\.{3}$|…$/, '')}
        className="w-full bg-transparent border-b border-[var(--brand-card-border)] focus:border-[var(--brand-primary)] focus:outline-hidden pl-9 pr-3 py-2 text-sm"
        {...rest}
      />
      {value && (
        <button
          type="button"
          onClick={() =>
            onChange({ target: { value: '' } })
          }
          className="field-action absolute right-2 top-1/2 -translate-y-1/2 p-0.5 text-[var(--brand-text-muted)] hover:text-[var(--brand-text-primary)] transition-colors"
          aria-label={clearLabel}
        >
          <X size={14} />
        </button>
      )}
    </div>
  )
}
