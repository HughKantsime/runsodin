import { useQuery } from '@tanstack/react-query'
import { getEducationMode, pricingConfig } from '../api'
import { useLicense } from '../LicenseContext'
import { canAccessPage } from '../permissions'

export default function useNavigationAccess() {
  const lic = useLicense()
  const { data: pricingData } = useQuery({
    queryKey: ['pricing-config'],
    queryFn: () => pricingConfig.get(),
    refetchInterval: 30000,
  })
  const { data: educationData } = useQuery({
    queryKey: ['education-mode'],
    queryFn: () => getEducationMode(),
    refetchInterval: 30000,
  })
  const adv = (pricingData?.ui_mode || 'advanced') === 'advanced'
  const educationMode = educationData?.enabled || false
  const showOrders = adv && lic.isPro && !educationMode && canAccessPage('jobs')
  return { adv, educationMode, lic, showOrders }
}
