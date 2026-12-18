/** The report assembled from the dialog's state, and the browser family shown for it. */
import { describe, expect, it } from "vitest"
import { browserName, buildReport } from "./report"

const evidence = {
  client_errors: [{ at: "2025-01-01T00:00:00Z", kind: "error" as const, message: "boom" }],
  client_warnings: [{ at: "2025-01-01T00:00:00Z", kind: "warn" as const, message: "hmm" }],
  recent_routes: ["/a"],
  api_failures: [],
}
const environment = {
  viewport: { width: 1, height: 2, device_pixel_ratio: 1 },
  webgl: { webgl2: true, renderer: null },
  theme: "light" as const,
  project_id: null,
  network_id: null,
  map: null,
  recent_routes: ["/a"],
}
const image = {
  name: "a.png",
  media_type: "image/png" as const,
  data: "QUJD",
  preview: "data:x",
}
const base = {
  kind: "bug" as const,
  comment: "  hello  ",
  contact: "  me@example.org ",
  diagnostics: true,
  route: "/p",
  userAgent: "UA",
  sessionId: "s1",
  evidence,
  environment,
  snapshot: null,
  images: [image],
}

const assistant = {
  message_id: "11111111-2222-4333-8444-555555555555",
  tool_calls: [{ name: "run", args: "{}", error: "boom" }],
}

describe("buildReport", () => {
  it("stamps the assistant origin and context from a draft", () => {
    const report = buildReport({ ...base, draft: { origin: "assistant", assistant } })
    expect(report.origin).toBe("assistant")
    expect(report.diagnostics?.assistant).toEqual(assistant)
  })

  it("leaves the assistant context out with diagnostics off but keeps the origin", () => {
    const report = buildReport({
      ...base,
      diagnostics: false,
      draft: { origin: "assistant", assistant },
    })
    expect(report.origin).toBe("assistant")
    expect(report.diagnostics).not.toHaveProperty("assistant")
  })

  it("trims, keeps context and evidence, and drops the thumbnail", () => {
    expect(buildReport(base)).toEqual({
      kind: "bug",
      origin: "dialog",
      comment: "hello",
      contact: "me@example.org",
      context: { route: "/p", user_agent: "UA", session_id: "s1" },
      diagnostics: {
        client_errors: evidence.client_errors,
        client_warnings: evidence.client_warnings,
        api_failures: [],
        environment,
        snapshot: null,
      },
      images: [{ name: "a.png", media_type: "image/png", data: "QUJD" }],
    })
  })

  it("with diagnostics off blanks the context and evidence and omits an empty contact", () => {
    const report = buildReport({ ...base, diagnostics: false, contact: " " })
    expect(report.context).toEqual({ route: "", user_agent: "" })
    expect(report.diagnostics).toEqual({
      client_errors: [],
      client_warnings: [],
      api_failures: [],
      environment: null,
      snapshot: null,
    })
    expect("contact" in report).toBe(false)
  })
})

describe("browserName", () => {
  it("resolves the Edge and Chrome overlap and cuts unknown agents", () => {
    expect(browserName("Mozilla Chrome/1 Safari/2 Edg/3")).toBe("Edge")
    expect(browserName("Mozilla Chrome/1 Safari/2")).toBe("Chrome")
    expect(browserName("x".repeat(60))).toBe("x".repeat(40))
  })
})
