import { useTranslation } from '../../contexts/I18nContext'
import { useRef, type KeyboardEvent, type PointerEvent } from 'react'
import type { Box, Layout } from '../../api/labelDesigns'

interface Props {
  layout: Layout
  image: string
  selected: number
  select: (index: number) => void
  change: (index: number, box: Partial<Box>) => void
  editable: boolean
}

export default function LabelCanvas({ layout, image, selected, select, change, editable }: Props) {
  const { t } = useTranslation()
  const canvas = useRef<HTMLDivElement>(null)
  const drag = useRef<{ index: number; startX: number; startY: number; box: Box; resize: boolean } | null>(null)
  const { width, height } = layout.page
  function adjust(index: number, box: Box, resize: boolean, dx: number, dy: number, dragging = false) {
    function bounded(value: number, delta: number, min: number, max: number) {
      if (!delta) return value
      const next = Number((value + delta).toFixed(dragging ? 2 : 12))
      return Math.min(max, Math.max(min, next))
    }
    change(index, resize ? {
      width: bounded(box.width, dx, 0.1, width - box.x), height: bounded(box.height, dy, 0.1, height - box.y),
    } : {
      x: bounded(box.x, dx, 0, width - box.width), y: bounded(box.y, dy, 0, height - box.height),
    })
  }

  function keyDown(event: KeyboardEvent, index: number, resize: boolean) {
    const step = event.shiftKey ? 0.1 : 1
    let dx = 0, dy = 0
    switch (event.key) {
      case 'ArrowLeft': dx = -step; break
      case 'ArrowRight': dx = step; break
      case 'ArrowUp': dy = -step; break
      case 'ArrowDown': dy = step; break
      default: return
    }
    event.preventDefault()
    select(index)
    adjust(index, layout.elements[index], resize, dx, dy)
  }

  function start(event: PointerEvent<HTMLButtonElement>, index: number, resize: boolean) {
    if (event.button !== 0 || event.pointerType === 'touch') return
    select(index)
    drag.current = { index, startX: event.clientX, startY: event.clientY, box: layout.elements[index], resize }
    event.currentTarget.setPointerCapture(event.pointerId)
  }
  function move(event: PointerEvent) {
    const state = drag.current
    const rect = canvas.current?.getBoundingClientRect()
    if (!state || !rect?.width || !rect.height) return
    const dx = (event.clientX - state.startX) * width / rect.width
    const dy = (event.clientY - state.startY) * height / rect.height
    adjust(state.index, state.box, state.resize, dx, dy, true)
  }
  return <div ref={canvas} role="group" aria-label={t('labels.preview')} className="relative w-full overflow-hidden bg-white border"
    style={{ aspectRatio: `${Math.max(10, width)} / ${Math.max(10, height)}` }}
    onPointerMove={move} onLostPointerCapture={() => { drag.current = null }}>
    {image && <img src={image} alt={t('labels.printed')} className="absolute inset-0 h-full w-full" />}
    {editable && layout.elements.map((box, index) => (
      <div key={index} className="absolute hidden md:block" style={{
        left: `${100 * box.x / width}%`, top: `${100 * box.y / height}%`,
        width: `${100 * box.width / width}%`, height: `${100 * box.height / height}%`,
      }}>
        <button type="button" aria-label={t('labels.move', { number: index + 1 })} onClick={() => select(index)}
          className={`absolute inset-0 cursor-move border border-dashed ${selected === index ? 'border-blue-600' : 'border-gray-400'}`}
          onKeyDown={e => keyDown(e, index, false)} onPointerDown={e => start(e, index, false)} />
        {selected === index && <button type="button" aria-label={t('labels.resize', { number: index + 1 })}
          className="absolute bottom-0 right-0 w-3 h-3 bg-blue-600 cursor-se-resize"
          onKeyDown={e => keyDown(e, index, true)} onPointerDown={e => start(e, index, true)} />}
      </div>
    ))}
  </div>
}
