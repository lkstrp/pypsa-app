import { describe, expect, it } from "vitest"
import { modelsTarget, splitModelId } from "./model-names"

describe("splitModelId", () => {
  it("splits on the last slash", () => {
    expect(splitModelId("openai/gpt-4o")).toEqual({ prefix: "openai", name: "gpt-4o" })
  })

  it("splits a nested id on its last slash only", () => {
    expect(splitModelId("meta/llama/3.1-70b")).toEqual({ prefix: "meta/llama", name: "3.1-70b" })
  })

  it("has no prefix for an id without a slash", () => {
    expect(splitModelId("gpt-4o")).toEqual({ prefix: "", name: "gpt-4o" })
  })
})

describe("modelsTarget", () => {
  it("opens the Settings dialog at Assistant model when the settings dialog manages models", () => {
    expect(modelsTarget("settings_dialog")).toEqual({ kind: "dialog", section: "assistant-model" })
  })

  it("links a server admin to the Admin > Models tab", () => {
    expect(modelsTarget("admin_page")).toEqual({ kind: "link", to: "/admin/models" })
  })
})
