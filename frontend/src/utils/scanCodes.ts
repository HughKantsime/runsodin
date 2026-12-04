export function decodeLabelPart(value: string) {
  try {
    return decodeURIComponent(value)
  } catch {
    throw new Error('That code is not a serial label.')
  }
}
