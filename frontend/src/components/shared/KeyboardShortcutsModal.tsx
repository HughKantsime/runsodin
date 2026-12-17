import { renderNamed } from '../../i18n/renderNamed'
import type { Translate } from '../../i18n/translate'
import { useTranslation } from '../../contexts/I18nContext'
import { canAccessPage } from '../../permissions'
import { Modal } from '../ui'

interface ShortcutItem {
  keys: string[]
  action: string
  page?: string
}

interface ShortcutGroup {
  category: string
  items: ShortcutItem[]
}

const shortcuts = (t: Translate): ShortcutGroup[] => [
  { category: t('frame.navigation'), items: [
    { keys: ['g', 'd'], action: t('nav.dashboard') },
    { keys: ['g', 'j'], action: t('nav.jobs') },
    { keys: ['g', 'p'], action: t('nav.printers') },
    { keys: ['g', 'c'], action: t('nav.cameras') },
    { keys: ['g', 'u'], action: t('nav.upload') },
    { keys: ['g', 'm'], action: t('nav.models') },
    { keys: ['g', 's'], action: t('nav.spools') },
    { keys: ['g', 'o'], action: t('nav.orders') },
    { keys: ['g', 'a'], action: t('nav.analytics') },
    { keys: ['g', 't'], action: t('nav.timeline') },
    { keys: ['g', 'l'], action: t('nav.alerts') },
    { keys: ['g', 'x'], action: t('nav.settings'), page: 'settings' },
  ]},
  { category: t('common.actions'), items: [
    { keys: ['⌘', 'K'], action: t('frame.global') },
    { keys: ['?'], action: t('frame.show_help') },
    { keys: ['Esc'], action: t('frame.cancel') },
    { keys: ['f'], action: t('frame.control_room') },
    { keys: ['n'], action: t('frame.new_item') },
  ]},
]

interface KeyboardShortcutsModalProps {
  onClose: () => void
}

export default function KeyboardShortcutsModal({ onClose }: KeyboardShortcutsModalProps) {
  const { t } = useTranslation()
  return (
    <Modal isOpen={true} onClose={onClose} title={t('frame.shortcuts')} size="lg" mobileSheet={false}>
      <div className="space-y-5">
        {shortcuts(t).map(group => (
          <div key={group.items[0].keys[0]}>
            <h3 className="text-xs font-medium text-[var(--brand-text-secondary)] uppercase tracking-wider mb-2">
              {group.category}
            </h3>
            <div className="space-y-1.5">
              {group.items.filter(item => !item.page || canAccessPage(item.page)).map(item => (
                <div key={item.keys.join('-')} className="flex items-center justify-between py-1">
                  <span className="text-sm text-[var(--brand-text-muted)]">{item.action}</span>
                  <div className="flex items-center gap-1">
                    {item.keys.map((key, i) => (
                      <span key={i}>
                        {i > 0 && <span className="text-[var(--brand-text-muted)] mx-0.5">+</span>}
                        <kbd className="inline-flex items-center justify-center min-w-[24px] px-1.5 py-0.5 text-xs font-mono bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md text-[var(--brand-text-primary)]">
                          {key}
                        </kbd>
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="pt-3 border-t border-[var(--brand-card-border)] text-center mt-4">
        <span className="text-xs text-[var(--brand-text-muted)]">{renderNamed(t('frame.toggle'), { key: <kbd className="px-1 py-0.5 text-xs font-mono bg-[var(--brand-card-bg)] border border-[var(--brand-card-border)] rounded-md">?</kbd> })}</span>
      </div>
    </Modal>
  )
}
