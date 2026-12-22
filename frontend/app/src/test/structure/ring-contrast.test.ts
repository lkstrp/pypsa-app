import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { contrast, oklchToLinear } from "../contrast"

// DESIGN.md §8: the focus ring holds 3:1 against every surface it can sit on.
const CSS = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "..", "..", "tokens.css"),
  "utf8",
)
const SURFACES = ["background", "card", "popover", "muted", "accent", "sidebar", "ground", "chrome"]
const SCHEMES = { ":root": /^:root\s*\{([^}]*)\}/m, ".dark": /^\.dark\s*\{([^}]*)\}/m }

function token(block: string, name: string): string {
  const m = new RegExp(`--${name}:\\s*([^;]+);`).exec(block)
  if (!m) throw new Error(`--${name} missing`)
  return m[1].trim()
}

function block(scheme: keyof typeof SCHEMES): string {
  const m = SCHEMES[scheme].exec(CSS)
  if (!m) throw new Error(`${scheme} block missing from tokens.css`)
  return m[1]
}

describe("focus ring contrast", () => {
  const cases = (Object.keys(SCHEMES) as (keyof typeof SCHEMES)[]).flatMap((scheme) =>
    SURFACES.map((surface) => ({ scheme, surface })),
  )

  it.each(cases)("$scheme --ring vs --$surface is at least 3:1", ({ scheme, surface }) => {
    const css = block(scheme)
    const ratio = contrast(oklchToLinear(token(css, "ring")), oklchToLinear(token(css, surface)))
    expect(ratio).toBeGreaterThanOrEqual(3)
  })

  it.each(Object.keys(SCHEMES))("%s --ground differs from --accent", (scheme) => {
    const css = block(scheme as keyof typeof SCHEMES)
    expect(token(css, "ground")).not.toBe(token(css, "accent"))
  })
})

describe("ground text contrast", () => {
  const cases = (Object.keys(SCHEMES) as (keyof typeof SCHEMES)[]).flatMap((scheme) =>
    ["ground-foreground", "ground-muted", "foreground", "muted-foreground"].map((fg) => ({
      scheme,
      fg,
    })),
  )

  it.each(cases)("$scheme --$fg on --ground is at least 4.5:1", ({ scheme, fg }) => {
    const css = block(scheme)
    const ratio = contrast(oklchToLinear(token(css, fg)), oklchToLinear(token(css, "ground")))
    expect(ratio).toBeGreaterThanOrEqual(4.5)
  })
})
