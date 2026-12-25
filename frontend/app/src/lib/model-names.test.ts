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
  it("sends a user managing models in Settings to the Assistant model section", () => {
    expect(modelsTarget("settings_page")).toBe("/settings/assistant-model")
  })

  it("sends a server admin to the Admin > Models tab", () => {
    expect(modelsTarget("admin_page")).toBe("/admin/models")
  })
})
