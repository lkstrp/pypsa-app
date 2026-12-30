import { describe, expect, it } from "vitest"
import { fastestMs } from "@/test/fastest-ms"
import {
  chartLineIndexes,
  containerCloses,
  entityRefOpener,
  entityRefPattern,
  findContainer,
  parseAttrs,
  parseEntityRef,
  parseLeafLine,
  trailingRefPattern,
  type SourceScope,
} from "."

const KINDS = ["run", "network", "report"]

describe("attrs", () => {
  it("takes no key from the middle of a word", () => {
    expect(parseAttrs('1a="x" -b=y c="z"')).toEqual({ c: "z" })
  })

  it("reads a long word in linear time", () => {
    const src = "a".repeat(200_000)
    expect(fastestMs(() => parseAttrs(src))).toBeLessThan(1000)
  }, 60_000)
})

describe("leaf line", () => {
  it("accepts whitespace after the closing brace", () => {
    expect(parseLeafLine('::chart{title="x"}  \t')).toEqual({
      name: "chart",
      attrs: { title: "x" },
      raw: '::chart{title="x"}',
    })
  })

  it("rejects a directive mid-line", () => {
    expect(parseLeafLine('text ::chart{title="x"}')).toBeNull()
  })

  it("rejects trailing text and further lines", () => {
    expect(parseLeafLine('::chart{a="1"} tail')).toBeNull()
    expect(parseLeafLine('::chart{a="1"}\nmore')).toBeNull()
  })
})

describe("chartLineIndexes", () => {
  const indexes = (markdown: string) => chartLineIndexes(markdown.split("\n"))

  it("yields the chart lines, bare or with attrs", () => {
    expect(indexes('::chart{a="1"}\ntext ::chart{}\n::charts\n::chart \t')).toEqual([0, 3])
  })

  it("skips code blocks, an unclosed one to the end", () => {
    expect(indexes("````\n```\n::chart\n````\n::chart\n~~~\n::chart")).toEqual([4])
  })

  it("reads CRLF lines", () => {
    expect(indexes("```\r\n::chart\r\n```\r\n::chart\r")).toEqual([3])
  })

  it("takes backticks with a backtick after them as inline code", () => {
    expect(indexes("``` a `b`\n::chart")).toEqual([1])
  })
})

describe("findContainer", () => {
  it("returns the inner text and raw", () => {
    expect(findContainer(":::row\n\na\n\n:::\nrest")).toEqual({
      name: "row",
      attrsText: undefined,
      raw: ":::row\n\na\n\n:::\n",
      inner: "\na\n",
    })
  })

  it("tracks nesting", () => {
    const found = findContainer(":::row\n:::row\nx\n:::\ny\n:::\nafter")
    expect(found?.inner).toBe(":::row\nx\n:::\ny")
  })

  it("ignores markers inside a fence", () => {
    const found = findContainer(":::row\n```\n:::\n```\n:::")
    expect(found?.inner).toBe("```\n:::\n```")
  })

  it("keeps a longer fence open across a shorter fence line", () => {
    const found = findContainer(":::row\n````\n```\n:::\n````\n:::")
    expect(found?.inner).toBe("````\n```\n:::\n````")
  })

  it("closes a fence on an indented closing line", () => {
    const found = findContainer(":::row\n```\nx\n  ```\n:::\nafter")
    expect(found?.inner).toBe("```\nx\n  ```")
  })

  it("closes after a list item that starts with a fence", () => {
    const found = findContainer(":::row\n- ```js\n  x\n  ```\n:::\nafter")
    expect(found?.inner).toBe("- ```js\n  x\n  ```")
  })

  it("ignores a four-colon junk line", () => {
    expect(findContainer(":::row\n::::\n:::")?.inner).toBe("::::")
  })

  it("is null when unclosed or not a container", () => {
    expect(findContainer(":::row\nx")).toBeNull()
    expect(findContainer("text")).toBeNull()
  })

  it("keeps attrs text", () => {
    expect(findContainer(':::row{a="1"}\nx\n:::')?.attrsText).toBe('{a="1"}')
  })

  it("answers from one scope for openers at any depth", () => {
    const source = ":::a\n:::b\n~~~\n:::\n~~~\n:::\ny\n:::\n:::c\nz"
    const scope: SourceScope = { source }
    const from = (marker: string) => source.slice(source.indexOf(marker))
    expect(findContainer(source, scope)?.inner).toBe(":::b\n~~~\n:::\n~~~\n:::\ny")
    expect(findContainer(from(":::b"), scope)?.inner).toBe("~~~\n:::\n~~~")
    expect(findContainer(from(":::c"), scope)).toBeNull()
    expect(containerCloses(from(":::b"), scope)).toBe(true)
    expect(containerCloses(from(":::c"), scope)).toBe(false)
    expect(containerCloses(from("y\n"), scope)).toBe(false)
  })

  it("answers many unclosed openers of one scope in linear time", () => {
    const source = ":::a\n\n".repeat(Math.ceil(200_000 / 6))
    const took = fastestMs(() => {
      const scope = { source }
      for (let at = 0; at < source.length; at += 6) containerCloses(source.slice(at), scope)
    })
    expect(took).toBeLessThan(1000)
  }, 60_000)
})

describe("entity ref", () => {
  it("parses a ref at the start of the source", () => {
    expect(parseEntityRef('`:run{id="a"} tail', KINDS)).toBeNull()
    expect(parseEntityRef(':run{id="a"} tail', KINDS)).toEqual({
      kind: "run",
      id: "a",
      raw: ':run{id="a"}',
    })
  })

  it("finds refs with a global pattern", () => {
    const found = [...'x :run{id="a"} y :report{id=\'b"\'}'.matchAll(entityRefPattern(KINDS, "g"))]
    expect(found.map((m) => m[1])).toEqual(["run", "report"])
  })

  it("takes a brace in a quoted value only", () => {
    expect(parseEntityRef(':run{x={ id="a"}', KINDS)).toBeNull()
    expect(parseEntityRef(':run{id="a{b"}', KINDS)?.id).toBe("a{b")
  })

  it("finds where a ref may open", () => {
    expect(entityRefOpener(KINDS).exec("a :runs{ :report{")?.index).toBe(9)
  })

  it("matches a trailing partial ref only", () => {
    const re = trailingRefPattern(KINDS)
    expect("see :network{id='a}b".replace(re, "")).toBe("see ")
    expect('see :run{id="a"} ok'.replace(re, "")).toBe('see :run{id="a"} ok')
  })
})
