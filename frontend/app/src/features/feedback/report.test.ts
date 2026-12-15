/** The report assembled from the dialog's state, and the browser family shown for it. */
import { describe, expect, it } from "vitest"
import { browserName, buildReport } from "./report"

const evidence = {
  client_errors: [{ at: "2025-01-01T00:00:00Z", kind: "error" as const, message: "boom" }],
  api_failures: [],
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
  snapshot: null,
  images: [image],
}

describe("buildReport", () => {
  it("trims, keeps context and evidence, and drops the thumbnail", () => {
    expect(buildReport(base)).toEqual({
      kind: "bug",
      comment: "hello",
      contact: "me@example.org",
      context: { route: "/p", user_agent: "UA", session_id: "s1" },
      diagnostics: { ...evidence, snapshot: null },
      images: [{ name: "a.png", media_type: "image/png", data: "QUJD" }],
    })
  })

  it("with diagnostics off blanks the context and evidence and omits an empty contact", () => {
    const report = buildReport({ ...base, diagnostics: false, contact: " " })
    expect(report.context).toEqual({ route: "", user_agent: "" })
    expect(report.diagnostics).toEqual({
      client_errors: [],
      api_failures: [],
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
