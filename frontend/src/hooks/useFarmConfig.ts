import { useQuery } from '@tanstack/react-query'
import { config as configApi } from '../api'

export function useFarmConfig(enabled: boolean) {
  return useQuery({
    queryKey: ['config'],
    queryFn: () => configApi.get(),
    enabled,
    staleTime: 30000,
  })
}
