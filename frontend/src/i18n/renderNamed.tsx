import { Fragment, type ReactNode } from 'react'

/** Insert React content by placeholder name, in the order chosen by the translator. */
export function renderNamed(message: string, values: Record<string, ReactNode>) {
  return message.split(/(\{\w+\})/).map((part, index) => {
    if (index % 2 === 0) return part
    const name = part.slice(1, -1)
    return <Fragment key={index}>{Object.prototype.hasOwnProperty.call(values, name) ? values[name] : part}</Fragment>
  })
}
