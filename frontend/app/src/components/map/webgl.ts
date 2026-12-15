let cached: boolean | null = null

/** Whether this browser hands out a WebGL2 context, probed once per page since maplibre throws from its constructor without one. */
export function webgl2Available(): boolean {
  if (cached !== null) return cached
  try {
    const canvas = document.createElement("canvas")
    cached = canvas.getContext("webgl2") !== null
  } catch {
    // Some sandboxes throw on getContext rather than returning null.
    cached = false
  }
  return cached
}

/** Test seam: forget the memoised answer. */
export function resetWebgl2Probe(): void {
  cached = null
}

let cachedRenderer: string | null | undefined

/** The GPU name from `WEBGL_debug_renderer_info`, probed once, or null. */
export function webglRenderer(): string | null {
  if (cachedRenderer !== undefined) return cachedRenderer
  cachedRenderer = null
  try {
    const canvas = document.createElement("canvas")
    const gl = (canvas.getContext("webgl2") ?? canvas.getContext("webgl")) as
      | WebGLRenderingContext
      | WebGL2RenderingContext
      | null
    if (!gl) return cachedRenderer
    try {
      const info = gl.getExtension("WEBGL_debug_renderer_info")
      if (info) {
        const value = gl.getParameter(info.UNMASKED_RENDERER_WEBGL)
        cachedRenderer = typeof value === "string" ? value : null
      }
    } finally {
      gl.getExtension("WEBGL_lose_context")?.loseContext()
    }
  } catch {
    cachedRenderer = null
  }
  return cachedRenderer
}

/** Test seam: forget the memoised renderer. */
export function resetWebglRendererProbe(): void {
  cachedRenderer = undefined
}
