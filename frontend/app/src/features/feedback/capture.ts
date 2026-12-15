/** Renders the page to an image file for the feedback dialog: snapdom for the DOM, a bitmap copy for each WebGL map. */
import { liveMaps } from "@/components/map"
import { MAX_IMAGE_BYTES, MAX_IMAGE_WIDTH } from "./images"

/** Marks an element the capture leaves out: the dialog, the region selector, the toaster. */
export const CAPTURE_EXCLUDE = "data-capture-exclude"
export const CAPTURE_EXCLUDE_SELECTOR = `[${CAPTURE_EXCLUDE}]`

const JPEG_QUALITY = 0.9

/** A viewport rectangle in CSS pixels. */
export interface CaptureRect {
  x: number
  y: number
  width: number
  height: number
}

/** Lays a 2D copy of each live map's GL canvas over it, since the GL buffer is cleared once drawn, and returns the remover. */
function standInForMaps(): () => void {
  const standIns: HTMLCanvasElement[] = []
  for (const map of liveMaps()) {
    map.redraw()
    const gl = map.getCanvas()
    const copy = document.createElement("canvas")
    copy.width = gl.width
    copy.height = gl.height
    copy.getContext("2d")?.drawImage(gl, 0, 0)
    copy.style.cssText = "position:absolute;pointer-events:none"
    copy.style.left = `${gl.offsetLeft}px`
    copy.style.top = `${gl.offsetTop}px`
    copy.style.width = gl.style.width || `${gl.clientWidth}px`
    copy.style.height = gl.style.height || `${gl.clientHeight}px`
    map.getCanvasContainer().append(copy)
    standIns.push(copy)
  }
  return () => standIns.forEach((copy) => copy.remove())
}

function encode(canvas: HTMLCanvasElement, type: string, quality?: number): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob(
      (blob) => (blob ? resolve(blob) : reject(new Error("The capture could not be encoded."))),
      type,
      quality,
    )
  })
}

const clamp = (value: number, max: number) => Math.min(Math.max(value, 0), max)

/** Captures `rect` of the page as a PNG, or a JPEG when the PNG is over the per-image cap. */
export async function capturePage(rect: CaptureRect): Promise<File> {
  const dpr = window.devicePixelRatio || 1
  const removeStandIns = standInForMaps()
  try {
    const { snapdom } = await import("@zumer/snapdom")
    const result = await snapdom(document.body, {
      // snapdom multiplies `scale` by its own `dpr` (default: the device ratio), so pin the one.
      scale: 1,
      dpr,
      exclude: [CAPTURE_EXCLUDE_SELECTOR],
    })
    const rendered = await result.toCanvas()
    const body = document.body.getBoundingClientRect()
    const sx = clamp(Math.round((rect.x - body.left) * dpr), rendered.width)
    const sy = clamp(Math.round((rect.y - body.top) * dpr), rendered.height)
    const sw = clamp(Math.round(rect.width * dpr), rendered.width - sx)
    const sh = clamp(Math.round(rect.height * dpr), rendered.height - sy)
    if (sw === 0 || sh === 0) throw new Error("The selection is outside the page.")
    // The 2 MB check must see the pixels prepareImage will keep.
    const shrink = Math.min(1, MAX_IMAGE_WIDTH / sw)
    const out = document.createElement("canvas")
    out.width = Math.max(1, Math.round(sw * shrink))
    out.height = Math.max(1, Math.round(sh * shrink))
    const ctx = out.getContext("2d")
    if (!ctx) throw new Error("The capture could not be processed.")
    ctx.drawImage(rendered, sx, sy, sw, sh, 0, 0, out.width, out.height)
    let blob = await encode(out, "image/png")
    let ext = "png"
    if (blob.size > MAX_IMAGE_BYTES) {
      // JPEG has no alpha, which would turn transparent areas black.
      ctx.globalCompositeOperation = "destination-over"
      ctx.fillStyle = "#fff"
      ctx.fillRect(0, 0, out.width, out.height)
      blob = await encode(out, "image/jpeg", JPEG_QUALITY)
      ext = "jpg"
    }
    const now = new Date()
    const stamp =
      [now.getHours(), now.getMinutes(), now.getSeconds()]
        .map((n) => String(n).padStart(2, "0"))
        .join("") + `-${String(now.getMilliseconds()).padStart(3, "0")}`
    return new File([blob], `capture-${stamp}.${ext}`, { type: blob.type })
  } finally {
    removeStandIns()
  }
}
