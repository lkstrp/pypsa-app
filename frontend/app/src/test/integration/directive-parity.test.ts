/** `tests/fixtures/directives.json`, the cases pytest reads too: both grammars must agree on every one. */
import { describe, expect, it } from "vitest"
import { citeDirective } from "@/features/charts/attrs"
import { chartLine, chartLineAttrs, chartNodeAttrs } from "@/features/reports/doc/chart-node"
import { editorMarkdown, newReportEditor } from "@/features/reports/doc/editor"
import { TABLE_NAME } from "@/features/reports/doc/table-directive-node"
import directives from "@fixtures/directives.json"

import {
  formatAttrs,
  formatEntityRef,
  formatLeafLine,
  parseAttrs,
  parseEntityRef,
  parseLeafLine,
} from "@/lib/directive"

type Attrs = Record<string, string>

interface Fixtures {
  attrs: { src: string; attrs: Attrs; canonical: string }[]
  leaves: { line: string; name: string; attrs: Attrs; canonical: string }[]
  refs: { text: string; kind: string; id: string; canonical: string }[]
  literals: string[]
  charts: { line: string; attrs: Attrs }[]
  citations: { address: string; id: string | null; frame: Attrs; attrs: Attrs; line: string }[]
}

// The inferred JSON type unions every case's attr keys as optional undefined; this is the shape the cases have.
const fixtures = directives as unknown as Fixtures

const KINDS = ["run", "network", "report"]

/** The editor's serialization of a directive line: through the node attrs and back out. */
const reserialized = (line: string): string =>
  chartLine(chartLineAttrs(chartNodeAttrs(parseLeafLine(line)!.attrs)))

describe("attrs", () => {
  it.each(fixtures.attrs)("$src", ({ src, attrs, canonical }) => {
    expect(parseAttrs(src)).toEqual(attrs)
    expect(Object.keys(parseAttrs(src))).toEqual(Object.keys(attrs))
    expect(formatAttrs(attrs)).toBe(canonical)
    expect(parseAttrs(canonical)).toEqual(attrs)
  })
})

describe("leaves", () => {
  it.each(fixtures.leaves)("$line", ({ line, name, attrs, canonical }) => {
    expect(parseLeafLine(line)).toEqual({ name, attrs, raw: line.trim() })
    expect(formatLeafLine(name, attrs)).toBe(canonical)
  })
})

describe("refs", () => {
  it.each(fixtures.refs)("$text", ({ text, kind, id, canonical }) => {
    expect(parseEntityRef(text, KINDS)).toMatchObject({ kind, id, raw: text })
    expect(formatEntityRef(kind, id)).toBe(canonical)
    expect(parseEntityRef(canonical, KINDS)).toMatchObject({ kind, id })
  })

  it.each(fixtures.literals)("%s stays literal", (text) => {
    expect(parseEntityRef(text, KINDS)).toBeNull()
  })
})

describe("chart lines", () => {
  it.each(fixtures.charts)("the backend's line is the editor's: $line", ({ line, attrs }) => {
    expect(parseLeafLine(line)?.attrs).toEqual(attrs)
    expect(reserialized(line)).toBe(line)
  })
})

describe("citation lines", () => {
  it.each(fixtures.citations)("the backend's line is the editor's: $line", ({ line, attrs }) => {
    expect(parseLeafLine(line)?.attrs).toEqual(attrs)
    expect(reserialized(line)).toBe(line)
  })

  // The server adds the id on save, so it must land where the editor writes it.
  it.each(fixtures.citations)("citeDirective writes it, short of the id: $line", (c) => {
    const node = chartNodeAttrs(parseLeafLine(citeDirective(c.address, c.frame))!.attrs)
    expect(chartLine(chartLineAttrs({ ...node, id: c.id }))).toBe(c.line)
    if (c.id === null) expect(citeDirective(c.address, c.frame)).toBe(c.line)
  })
})

describe("table lines", () => {
  const tables = fixtures.leaves.filter((leaf) => leaf.name === "table")

  it.each(tables)("the editor draws and keeps the backend's line: $line", ({ line }) => {
    const editor = newReportEditor({ content: line, editable: true })
    expect(editor.getJSON().content?.[0]?.type).toBe(TABLE_NAME)
    expect(editorMarkdown(editor)).toBe(line)
    editor.destroy()
  })
})
