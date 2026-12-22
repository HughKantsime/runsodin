import type { Translate } from '../i18n/translate'
import stages from './printStages.json'

const stageKeys = new Map(stages.map(label => {
  const slug = label.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '')
  return [label, `stage.${slug}`]
}))

export function stageLabel(stage: string | null | undefined, t: Translate) {
  if (!stage) return stage
  const key = stageKeys.get(stage)
  if (key) return t(key)
  const numbered = /^Stage (\d+)$/.exec(stage)
  return numbered ? t('stage.numbered', { n: numbered[1] }) : stage
}
