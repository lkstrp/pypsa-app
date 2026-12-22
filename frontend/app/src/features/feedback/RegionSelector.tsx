/** Full-viewport overlay that resolves a dragged rectangle, or null on Esc. */
import { useEffect, useState, type CSSProperties, type PointerEvent } from "react"
import { createPortal } from "react-dom"
import { Badge } from "@/components/ui/badge"
import { Surface } from "@/components/ui/surface"
import { CAPTURE_EXCLUDE, type CaptureRect } from "./capture"

const MIN_SIZE = 8

interface Drag {
  startX: number
  startY: number
  x: number
  y: number
}

function toRect(d: Drag): CaptureRect {
  return {
    x: Math.min(d.startX, d.x),
    y: Math.min(d.startY, d.y),
    width: Math.abs(d.x - d.startX),
    height: Math.abs(d.y - d.startY),
  }
}

export function RegionSelector({ onDone }: { onDone: (rect: CaptureRect | null) => void }) {
  const [drag, setDrag] = useState<Drag | null>(null)

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return
      // Claimed, so the shortcut host leaves this Esc from stopping the agent.
      e.preventDefault()
      onDone(null)
    }
    // Capture, so it runs ahead of the shortcut host's bubble listener on window.
    window.addEventListener("keydown", onKey, true)
    return () => window.removeEventListener("keydown", onKey, true)
  }, [onDone])

  const onPointerDown = (e: PointerEvent<HTMLDivElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId)
    setDrag({
      startX: e.clientX,
      startY: e.clientY,
      x: e.clientX,
      y: e.clientY,
    })
  }

  const onPointerMove = (e: PointerEvent<HTMLDivElement>) => {
    if (drag) setDrag({ ...drag, x: e.clientX, y: e.clientY })
  }

  const onPointerUp = (e: PointerEvent<HTMLDivElement>) => {
    if (!drag) return
    const rect = toRect({ ...drag, x: e.clientX, y: e.clientY })
    setDrag(null)
    if (rect.width < MIN_SIZE || rect.height < MIN_SIZE) return
    onDone(rect)
  }

  const rect = drag ? toRect(drag) : null
  const box = rect
    ? ({
        "--x": `${rect.x}px`,
        "--y": `${rect.y}px`,
        "--w": `${rect.width}px`,
        "--h": `${rect.height}px`,
        "--below": `${rect.y + rect.height + 6}px`,
      } as CSSProperties)
    : undefined
  const dpr = window.devicePixelRatio || 1

  return createPortal(
    <div
      {...{ [CAPTURE_EXCLUDE]: "" }}
      data-testid="region-selector"
      className="fixed inset-0 z-capture cursor-crosshair touch-none select-none"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={() => setDrag(null)}
    >
      {rect ? (
        <>
          <Surface
            variant="capture"
            className="pointer-events-none absolute top-(--y) left-(--x) h-(--h) w-(--w) outline-2 outline-primary"
            style={box}
          />
          <Badge
            variant="tag"
            size="lg"
            className="pointer-events-none absolute top-(--below) left-(--x) h-auto px-3 py-1.5"
            style={box}
          >
            <span className="font-mono">
              {Math.round(rect.width * dpr)} × {Math.round(rect.height * dpr)} px
            </span>
          </Badge>
        </>
      ) : (
        <div className="pointer-events-none absolute inset-0 bg-(--capture-dim)" />
      )}
      <Badge
        variant="tag"
        size="lg"
        className="pointer-events-none absolute top-4 left-1/2 -translate-x-1/2 h-auto px-3 py-1.5"
      >
        Drag over the page to capture
        <span className="hidden pointer-fine:inline"> · Esc cancel</span>
      </Badge>
    </div>,
    document.body,
  )
}
