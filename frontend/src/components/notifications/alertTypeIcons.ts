import { ServerCrash, WifiOff, type LucideIcon } from 'lucide-react'
import type { AlertType } from '../../types/notification'

export const alertTypeIcons: Partial<Record<AlertType, LucideIcon>> = { printer_offline: WifiOff, system: ServerCrash }
