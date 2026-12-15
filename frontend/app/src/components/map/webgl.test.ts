import { afterEach, describe, expect, it, vi } from "vitest"

// The global setup mocks this module to always available.
vi.unmock("@/components/map/webgl")

const { resetWebgl2Probe, resetWebglRendererProbe, webgl2Available, webglRenderer } =
  await import("./webgl")

describe("webgl2Available", () => {
  afterEach(() => {
    vi.restoreAllMocks()
    resetWebgl2Probe()
  })

  it("is true when the canvas hands out a webgl2 context", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      {} as WebGL2RenderingContext,
    )
    expect(webgl2Available()).toBe(true)
  })

  it("is false when the canvas returns no context", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    expect(webgl2Available()).toBe(false)
  })

  it("is false when getContext throws", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(webgl2Available()).toBe(false)
  })

  it("memoises the first answer", () => {
    const spy = vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    expect(webgl2Available()).toBe(false)
    expect(webgl2Available()).toBe(false)
    expect(spy).toHaveBeenCalledTimes(1)
  })
})

describe("webglRenderer", () => {
  const UNMASKED = 0x9246

  function context(over: Partial<Record<string, unknown>> = {}) {
    const lose = { loseContext: vi.fn() }
    const gl = {
      getExtension: vi.fn((name: string) =>
        name === "WEBGL_debug_renderer_info"
          ? { UNMASKED_RENDERER_WEBGL: UNMASKED }
          : name === "WEBGL_lose_context"
            ? lose
            : null,
      ),
      getParameter: vi.fn((p: number) => (p === UNMASKED ? "Test GPU" : null)),
      ...over,
    }
    return { gl, lose }
  }

  afterEach(() => {
    vi.restoreAllMocks()
    resetWebglRendererProbe()
  })

  it("reads the unmasked renderer and releases the context", () => {
    const { gl, lose } = context()
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      gl as unknown as WebGL2RenderingContext,
    )
    expect(webglRenderer()).toBe("Test GPU")
    expect(lose.loseContext).toHaveBeenCalled()
  })

  it("falls back to webgl when webgl2 gives no context", () => {
    const { gl } = context()
    const spy = vi
      .spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockImplementation(((type: string) => (type === "webgl" ? gl : null)) as never)
    expect(webglRenderer()).toBe("Test GPU")
    expect(spy).toHaveBeenCalledWith("webgl")
  })

  it("is null without a context", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null)
    expect(webglRenderer()).toBeNull()
  })

  it("is null without the debug extension", () => {
    const { gl } = context({ getExtension: vi.fn(() => null) })
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
      gl as unknown as WebGL2RenderingContext,
    )
    expect(webglRenderer()).toBeNull()
  })

  it("is null when the read throws", () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(() => {
      throw new Error("blocked")
    })
    expect(webglRenderer()).toBeNull()
  })

  it("probes once", () => {
    const { gl } = context()
    const spy = vi
      .spyOn(HTMLCanvasElement.prototype, "getContext")
      .mockReturnValue(gl as unknown as WebGL2RenderingContext)
    webglRenderer()
    webglRenderer()
    expect(spy).toHaveBeenCalledTimes(1)
  })
})
