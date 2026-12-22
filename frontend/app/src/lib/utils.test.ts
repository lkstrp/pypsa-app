import { readFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { cn, FONT_SIZE_TOKENS, SHADOW_TOKENS, Z_LEVELS } from "./utils"

const INDEX_CSS = join(dirname(fileURLToPath(import.meta.url)), "..", "index.css")

describe("cn() z-index scale", () => {
  it("keeps the higher named level", () => {
    expect(cn("z-raised", "z-overlay")).toBe("z-overlay")
  })

  it("lets a named level replace a numeric z", () => {
    expect(cn("z-10", "z-sticky")).toBe("z-sticky")
  })

  it("matches the @utility z-* blocks in index.css", () => {
    const css = readFileSync(INDEX_CSS, "utf8")
    const names = [...css.matchAll(/@utility z-(\w+)/g)].map((m) => m[1])
    expect(new Set(names)).toEqual(new Set(Z_LEVELS))
    for (const name of names) {
      expect(cn("z-50", `z-${name}`)).toBe(`z-${name}`)
    }
  })
})

describe("cn() custom tokens", () => {
  it("keeps a custom font-size beside a text colour", () => {
    for (const size of FONT_SIZE_TOKENS) {
      expect(cn(`text-${size}`, "text-muted-foreground")).toBe(`text-${size} text-muted-foreground`)
      expect(cn("text-muted-foreground", `text-${size}`)).toBe(`text-muted-foreground text-${size}`)
    }
  })

  it("lets a custom font-size replace a stock one", () => {
    expect(cn("text-sm", "text-caption")).toBe("text-caption")
  })

  it("keeps a custom shadow beside a shadow colour and replaces a stock shadow", () => {
    for (const name of SHADOW_TOKENS) {
      expect(cn(`shadow-${name}`, "shadow-primary")).toBe(`shadow-${name} shadow-primary`)
      expect(cn("shadow-sm", `shadow-${name}`)).toBe(`shadow-${name}`)
    }
  })

  it("registers every --text-* token in tokens.css", () => {
    const css = readFileSync(join(dirname(INDEX_CSS), "tokens.css"), "utf8")
    const names = [...css.matchAll(/--text-([a-z0-9]+(?:-[a-z0-9]+)*):/g)].map((m) => m[1])
    expect(new Set(names)).toEqual(new Set(FONT_SIZE_TOKENS))
  })
})
