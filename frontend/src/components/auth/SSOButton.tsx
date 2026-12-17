import { useTranslation } from '../../contexts/I18nContext'
import { useState, useEffect } from 'react';
import { Shield } from 'lucide-react';

/**
 * SSO Login Button - Shows "Sign in with Microsoft" if OIDC is enabled
 */
interface SSOConfig { enabled: boolean; display_name?: string }

export default function SSOButton({ divider = false }: { divider?: boolean } = {}): React.ReactElement | null {
  const { t } = useTranslation()
  const [config, setConfig] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    // Check if SSO is enabled
    fetch('/api/auth/oidc/config')
      .then(res => res.json())
      .then(data => {
        setConfig(data);
        setLoading(false);
      })
      .catch(() => setLoading(false));
  }, []);

  if (loading || !config?.enabled) {
    return null;
  }

  const handleSSO = () => {
    // Redirect to OIDC login endpoint
    window.location.href = '/api/auth/oidc/login';
  };

  return (
    <div>
      {/* The "or" only makes sense when there is a second way to sign in. */}
      {divider && <div className="flex items-center gap-3 my-6">
        <div className="flex-1 border-t" style={{ borderColor: 'var(--brand-input-border)' }} />
        <span className="text-xs" style={{ color: 'var(--brand-text-muted)' }}>{t('login.or')}</span>
        <div className="flex-1 border-t" style={{ borderColor: 'var(--brand-input-border)' }} />
      </div>}
      <button
        onClick={handleSSO}
        className="w-full flex items-center justify-center gap-2 px-4 py-2.5
                   bg-transparent border border-[var(--brand-card-border)] hover:bg-[var(--brand-input-bg)] rounded-md
                   transition-colors font-medium"
        style={{ color: 'var(--brand-text-secondary)' }}
      >
        <Shield size={18} />
        {config.display_name || t('login.provider')}
      </button>
    </div>
  );
}
