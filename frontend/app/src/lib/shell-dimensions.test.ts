import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { MIN_CONTENT_PX, SHELL } from "./shell-dimensions"

const CSS = readFileSync(join(dirname(fileURLToPath(import.meta.url)), "..", "tokens.css"), "utf8")

const px = (name: string) => {
  const m = new RegExp(`--${name}:\\s*([\\d.]+)px;`).exec(CSS)
  if (!m) throw new Error(`--${name} missing or not in px`)
  return Number(m[1])
}

describe("tokens.css", () => {
  it("carries the shell's gap", () => {
    expect(px("stage-gap")).toBe(SHELL.gap)
  })

  it("puts the inspector beside the content only where both fit", () => {
    expect(px("container-beside")).toBe(MIN_CONTENT_PX + SHELL.inspector)
  })
})
