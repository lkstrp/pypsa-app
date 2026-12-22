import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { composite, contrast, mixOklab, oklchToLinear } from "../contrast"

// The callout paints `color-mix(in oklab, tone 10%, transparent)` over the page, with its icon
// and label in `color-mix(in oklab, tone 80%, foreground)` and the body in --foreground.
const CSS = readFileSync(
  join(dirname(fileURLToPath(import.meta.url)), "..", "..", "tokens.css"),
  "utf8",
)
const SCHEMES = { light: /^:root\s*\{([^}]*)\}/m, dark: /^\.dark\s*\{([^}]*)\}/m }
const TONES = ["info", "success", "warning", "destructive"]

function color(scheme: keyof typeof SCHEMES, name: string) {
  const block = SCHEMES[scheme].exec(CSS)?.[1] ?? ""
  const m = new RegExp(`--${name}:\\s*([^;]+);`).exec(block)
  if (!m) throw new Error(`--${name} missing in ${scheme}`)
  return oklchToLinear(m[1].trim())
}

const cases = (Object.keys(SCHEMES) as (keyof typeof SCHEMES)[]).flatMap((scheme) =>
  TONES.map((tone) => ({ scheme, tone })),
)

describe("callout contrast", () => {
  it.each(cases)("$scheme $tone: ink on the tint is at least 4.5:1", ({ scheme, tone }) => {
    const fg = color(scheme, "foreground")
    const tint = composite(color(scheme, tone), color(scheme, "background"), 0.1)
    const ink = mixOklab(color(scheme, tone), fg, 0.2)
    expect(contrast(ink, tint)).toBeGreaterThanOrEqual(4.5)
  })

  it.each(cases)("$scheme $tone: foreground on the tint is at least 4.5:1", ({ scheme, tone }) => {
    const tint = composite(color(scheme, tone), color(scheme, "background"), 0.1)
    expect(contrast(color(scheme, "foreground"), tint)).toBeGreaterThanOrEqual(4.5)
  })

  it.each(Object.keys(SCHEMES) as (keyof typeof SCHEMES)[])(
    "%s important: foreground on --secondary is at least 4.5:1",
    (scheme) => {
      expect(
        contrast(color(scheme, "foreground"), color(scheme, "secondary")),
      ).toBeGreaterThanOrEqual(4.5)
    },
  )
})
