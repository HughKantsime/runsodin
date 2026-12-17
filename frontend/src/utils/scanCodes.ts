import { english } from '../i18n/translate'

export function decodeLabelPart(value: string, t = english) {
  try {
    return decodeURIComponent(value)
  } catch {
    throw new Error(t('jobAction.that_code_is_not_a'))
  }
}
