import { useTranslation } from '../../contexts/I18nContext'
import { Link, useSearchParams } from 'react-router-dom'
import ConnectSlicer from './ConnectSlicer'
import { UserRound } from 'lucide-react'
import { useState } from 'react'
import { Card, PageHeader } from '../../components/ui'
import MFASetup from '../../components/auth/MFASetup'
import APITokenManager from '../../components/auth/APITokenManager'
import SessionManager from '../../components/auth/SessionManager'
import PasswordCard from '../../components/auth/PasswordCard'
import { useQuery } from '@tanstack/react-query'
import type { User } from '../../types'

export default function Account() {
  const { t } = useTranslation()
  const { data: user } = useQuery<User>({ queryKey: ['auth', 'me'], enabled: false })
  const [sessionVersion, setSessionVersion] = useState(0)
  const [params] = useSearchParams()
  if (params.get('tab') === 'slicer') {
    return <ConnectSlicer key={user?.id} user={user} />
  }
  return <div className="p-4 md:p-6" key={user?.id}>
    <PageHeader icon={UserRound} title={t('nav.account')} subtitle={user?.username} />
    <div className="max-w-3xl space-y-4">
      {user?.has_local_password !== undefined && <PasswordCard hasLocalPassword={user.has_local_password}
        onChanged={() => setSessionVersion(version => version + 1)} />}
      <Card><MFASetup principalKey={user?.id} /></Card>
      <Card>
        <Link to="?tab=slicer" className="phone-link font-medium text-[var(--brand-text-primary)] underline">{t('slicerSetup.connect')}</Link>
      </Card>
      <Card><APITokenManager user={user} /></Card>
      <Card><SessionManager key={sessionVersion} /></Card>
    </div>
  </div>
}
