/** The page capture over a mocked snapdom. */
import type { Map as MaplibreMap } from "maplibre-gl"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { registerMap } from "@/components/map"
import { CAPTURE_EXCLUDE_SELECTOR, capturePage } from "./capture"
import { MAX_IMAGE_BYTES } from "./images"

const render = vi.hoisted(() => ({
  snapdom: vi.fn(),
  rendered: null as HTMLCanvasElement | null,
  during: null as (() => void) | null,
  fail: null as Error | null,
}))

vi.mock("@zumer/snapdom", () => ({ snapdom: render.snapdom }))

const draws: unknown[][] = []
const encodes: { type?: string; quality?: unknown; size: [number, number] }[] = []
let blobBytes: Record<string, number> = {}
const ctx = {
  drawImage: (...args: unknown[]) => draws.push(args),
  fillRect: vi.fn(),
  fillStyle: "",
}
const realGetContext = HTMLCanvasElement.prototype.getContext
const realToBlob = HTMLCanvasElement.prototype.toBlob

beforeEach(() => {
  draws.length = 0
  encodes.length = 0
  blobBytes = { "image/png": 10, "image/jpeg": 10 }
  vi.stubGlobal("devicePixelRatio", 2)
  HTMLCanvasElement.prototype.getContext = (() =>
    ctx) as unknown as typeof HTMLCanvasElement.prototype.getContext
  HTMLCanvasElement.prototype.toBlob = function (cb, type, quality) {
    encodes.push({ type, quality, size: [this.width, this.height] })
    cb(new Blob([new Uint8Array(blobBytes[type ?? "image/png"])], { type }))
  }
  const rendered = document.createElement("canvas")
  rendered.width = 1000
  rendered.height = 800
  render.rendered = rendered
  render.during = null
  render.fail = null
  render.snapdom.mockReset()
  render.snapdom.mockImplementation(async () => ({
    toCanvas: async () => {
      render.during?.()
      if (render.fail) throw render.fail
      return rendered
    },
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
  HTMLCanvasElement.prototype.getContext = realGetContext
  HTMLCanvasElement.prototype.toBlob = realToBlob
})

const rect = { x: 10, y: 20, width: 100, height: 50 }

describe("capturePage", () => {
  it("crops the rendered canvas in device pixels", async () => {
    await capturePage(rect)
    expect(draws.at(-1)).toEqual([render.rendered, 20, 40, 200, 100, 0, 0, 200, 100])
    expect(encodes[0].size).toEqual([200, 100])
  })

  it("scales a crop wider than the image cap down, keeping the aspect", async () => {
    await capturePage({ x: 0, y: 0, width: 500, height: 100 })
    expect(encodes[0].size).toEqual([1000, 200])
    const wide = document.createElement("canvas")
    wide.width = 6000
    wide.height = 2000
    render.snapdom.mockImplementation(async () => ({ toCanvas: async () => wide }))
    encodes.length = 0
    await capturePage({ x: 0, y: 0, width: 3000, height: 600 })
    expect(encodes[0].size).toEqual([2000, 400])
  })

  it("clamps the crop to the rendered canvas", async () => {
    await capturePage({ x: 400, y: 380, width: 200, height: 100 })
    expect(draws.at(-1)).toEqual([render.rendered, 800, 760, 200, 40, 0, 0, 200, 40])
  })

  it("keeps a small capture as PNG", async () => {
    const file = await capturePage(rect)
    expect(file.type).toBe("image/png")
    expect(file.name).toMatch(/^capture-\d{6}-\d{3}\.png$/)
    expect(encodes).toHaveLength(1)
  })

  it("re-encodes a PNG over the byte cap as JPEG at quality 0.9", async () => {
    blobBytes["image/png"] = MAX_IMAGE_BYTES + 1
    const file = await capturePage(rect)
    expect(file.type).toBe("image/jpeg")
    expect(file.name).toMatch(/^capture-\d{6}-\d{3}\.jpg$/)
    expect(encodes.at(-1)).toMatchObject({ type: "image/jpeg", quality: 0.9 })
  })

  it("hands the renderer the exclude selector at the device pixel ratio", async () => {
    await capturePage(rect)
    expect(CAPTURE_EXCLUDE_SELECTOR).toBe("[data-capture-exclude]")
    expect(render.snapdom).toHaveBeenCalledWith(
      document.body,
      expect.objectContaining({ exclude: [CAPTURE_EXCLUDE_SELECTOR], scale: 1, dpr: 2 }),
    )
  })
})

describe("capturePage over live maps", () => {
  function liveMap() {
    const container = document.createElement("div")
    const gl = document.createElement("canvas")
    gl.width = 400
    gl.height = 300
    container.append(gl)
    document.body.append(container)
    const map = {
      redraw: vi.fn(),
      getCanvas: () => gl,
      getCanvasContainer: () => container,
    }
    const off = registerMap(map as unknown as MaplibreMap)
    return { map, gl, container, off }
  }

  it("redraws the map and lays a stand-in over its canvas only while rendering", async () => {
    const { map, gl, container, off } = liveMap()
    let during: Element[] = []
    render.during = () => {
      during = [...container.children]
    }
    await capturePage(rect)
    expect(map.redraw).toHaveBeenCalledOnce()
    expect(during).toHaveLength(2)
    const standIn = during[1] as HTMLCanvasElement
    expect(standIn).not.toBe(gl)
    expect(standIn.style.position).toBe("absolute")
    expect(standIn.style.pointerEvents).toBe("none")
    expect([standIn.width, standIn.height]).toEqual([400, 300])
    expect(draws).toContainEqual([gl, 0, 0])
    expect([...container.children]).toEqual([gl])
    off()
    container.remove()
  })

  it("removes the stand-in when the renderer throws", async () => {
    const { gl, container, off } = liveMap()
    render.fail = new Error("render failed")
    await expect(capturePage(rect)).rejects.toThrow("render failed")
    expect([...container.children]).toEqual([gl])
    off()
    container.remove()
  })
})
