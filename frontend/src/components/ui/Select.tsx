import { useFoundry } from '../../hooks/themePreferences'
import { forwardRef, useId, type ReactNode, type SelectHTMLAttributes } from 'react'
import clsx from 'clsx'

interface SelectOption {
  value: string | number
  label: string
}

interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, 'size'> {
  label?: string
  error?: string
  options?: SelectOption[]
  size?: 'sm' | 'md'
  wrapperClassName?: string
  children?: ReactNode
}

const SIZE_CLASSES: Record<string, string> = {
  sm: 'py-1.5 text-xs',
  md: 'py-2 text-sm',
}

const Select = forwardRef<HTMLSelectElement, SelectProps>(function Select(
  { label, error, options, size = 'md', className, wrapperClassName, children, id, 'aria-describedby': ariaDescribedBy, ...rest },
  ref
) {
  const foundry = useFoundry()
  const generatedId = useId()
  const controlId = id || generatedId
  const errorId = `${controlId}-error`
  return (
    <div className={wrapperClassName}>
      {label && (
        <label htmlFor={controlId} className="block text-xs font-medium text-[var(--brand-text-secondary)] mb-1">{label}</label>
      )}
      <select
        data-foundry-ui={foundry ? 'control' : undefined}
        ref={ref}
        id={controlId}
        aria-invalid={error ? true : undefined}
        aria-describedby={[ariaDescribedBy, error ? errorId : ''].filter(Boolean).join(' ') || undefined}
        className={clsx(
          'w-full bg-[var(--brand-input-bg)] border border-[var(--brand-input-border)] rounded-lg px-3 text-[var(--brand-input-text)] focus:border-[var(--brand-primary)] focus:ring-1 focus:ring-[var(--brand-primary)] focus:outline-hidden',
          SIZE_CLASSES[size],
          error && 'border-[var(--status-failed)]',
          className
        )}
        {...rest}
      >
        {options
          ? options.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))
          : children}
      </select>
      {error && <p id={errorId} className="text-xs text-red-400 mt-1">{error}</p>}
    </div>
  )
})

export default Select
