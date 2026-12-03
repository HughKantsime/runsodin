import { useRef, type PointerEvent } from 'react'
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
  const canvas = useRef<HTMLDivElement>(null)
  const drag = useRef<{ index: number; startX: number; startY: number; box: Box; resize: boolean } | null>(null)
  const { width, height } = layout.page
  const clamp = (n: number, min: number, max: number) => Math.round(Math.max(min, Math.min(max, n)) * 100) / 100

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
    const b = state.box
    change(state.index, state.resize ? {
      width: clamp(b.width + dx, 0.1, width - b.x), height: clamp(b.height + dy, 0.1, height - b.y),
    } : { x: clamp(b.x + dx, 0, width - b.width), y: clamp(b.y + dy, 0, height - b.height) })
  }
  return <div ref={canvas} role="group" aria-label="Label preview" className="relative w-full overflow-hidden bg-white border"
    style={{ aspectRatio: `${Math.max(10, width)} / ${Math.max(10, height)}` }}
    onPointerMove={move} onLostPointerCapture={() => { drag.current = null }}>
    {image && <img src={image} alt="Printed label preview" className="absolute inset-0 h-full w-full" />}
    {editable && layout.elements.map((box, index) => (
      <div key={index} className="absolute hidden md:block" style={{
        left: `${100 * box.x / width}%`, top: `${100 * box.y / height}%`,
        width: `${100 * box.width / width}%`, height: `${100 * box.height / height}%`,
      }}>
        <button type="button" aria-label={`Move element ${index + 1}`} onClick={() => select(index)}
          className={`absolute inset-0 cursor-move border border-dashed ${selected === index ? 'border-blue-600' : 'border-gray-400'}`}
          onPointerDown={e => start(e, index, false)} />
        {selected === index && <button type="button" aria-label={`Resize element ${index + 1}`}
          className="absolute bottom-0 right-0 w-3 h-3 bg-blue-600 cursor-se-resize"
          onPointerDown={e => start(e, index, true)} />}
      </div>
    ))}
  </div>
}
