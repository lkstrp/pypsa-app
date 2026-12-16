import { describe, expect, it } from "vitest"
import "../kinds"
import {
  decodeLayout,
  encodeLayout,
  MIGRATORS,
  parseLayout,
  printLayout,
  type TokenTable,
} from "./codec"
import { listPanes, normalize, reid, type Layout, type Node } from "./model"

const table: TokenTable = {
  kindOf: (t) => ({ map: "map", net: "network", report: "report" })[t],
  tokenOf: (k) => ({ map: "map", network: "net", report: "report" })[k],
  resolves: (_k, id) => id !== "bad",
}

const tab = (kind: string, id: string) => ({ ref: { kind, id }, pinned: false, byAssistant: false })
const pane = (tabs: [string, string][], active = 0): Node => ({
  type: "pane",
  id: "",
  tabs: tabs.map(([k, i]) => tab(k, i)),
  active,
})
const split = (dir: "h" | "v", ...children: [Node, number][]): Node => ({
  type: "split",
  id: "",
  dir,
  children: children.map(([node, size]) => ({ node, size })),
})
const L = (root: Node): Layout => reid({ root })

const GOLDEN: [string, Layout][] = [
  ["#v1/map.a", L(pane([["map", "a"]]))],
  [
    "#v1/map.a~net.b*",
    L(
      pane(
        [
          ["map", "a"],
          ["network", "b"],
        ],
        1,
      ),
    ),
  ],
  [
    "#v1/h(v(map.a~net.b,report.c)58,report.d)",
    L(
      split(
        "h",
        [
          split(
            "v",
            [
              pane([
                ["map", "a"],
                ["network", "b"],
              ]),
              50,
            ],
            [pane([["report", "c"]]), 50],
          ),
          58,
        ],
        [pane([["report", "d"]]), 42],
      ),
    ),
  ],
  [
    "#v1/h(map.a:40,report.b:30,map.c)",
    L(
      split(
        "h",
        [pane([["map", "a"]]), 40],
        [pane([["report", "b"]]), 30],
        [pane([["map", "c"]]), 30],
      ),
    ),
  ],
  [
    "#v1/v(map.a,report.b,map.c)",
    L(
      split(
        "v",
        [pane([["map", "a"]]), 34],
        [pane([["report", "b"]]), 33],
        [pane([["map", "c"]]), 33],
      ),
    ),
  ],
]

describe("codec v1", () => {
  it.each(GOLDEN)("prints and parses %s", (str, layout) => {
    expect(printLayout(layout, table)).toBe(str)
    const r = parseLayout(str, table)
    expect(r).toEqual({ layout, unresolved: [] })
  })

  it("encodes an empty layout as null", () => {
    expect(encodeLayout({ root: null })).toBeNull()
    expect(encodeLayout({ root: { type: "pane", id: "p1", tabs: [], active: 0 } })).toBeNull()
  })

  it("re-encodes a same-direction nested split to a hash it can read", () => {
    const r = parseLayout("#v1/h(h(map.a:1,net.b)30,report.c)", table)
    if (!("layout" in r)) throw new Error("did not parse")
    const str = printLayout(normalize(r.layout), table)!
    expect("layout" in parseLayout(str, table)).toBe(true)
  })

  it("accepts a hash without the leading #", () => {
    expect("layout" in parseLayout("v1/map.a", table)).toBe(true)
  })

  it("escapes reserved characters and keeps / . ~ round-trippable", () => {
    const layout = L(
      pane(
        [
          ["map", "a/b.c~d"],
          ["report", "x%,()*:y"],
        ],
        1,
      ),
    )
    const str = printLayout(layout, table)!
    expect(str).toBe("#v1/map.a/b.c%7Ed~report.x%25%2C%28%29%2A%3Ay*")
    expect(parseLayout(str, table)).toEqual({ layout, unresolved: [] })
  })

  it("closes a truncated run of closing brackets", () => {
    const full = parseLayout("#v1/h(v(map.a,report.c)58,report.d)", table)
    expect(parseLayout("#v1/h(v(map.a,report.c)58,report.d", table)).toEqual(full)
    expect(parseLayout("#v1/h(v(map.a,report.c", table)).toMatchObject({
      layout: { root: { type: "split" } },
    })
  })

  it.each([
    ["unknown version", "#v9/map.a"],
    ["no version", "#map.a"],
    ["extra closing bracket", "#v1/h(map.a,report.b))"],
    ["empty pane", "#v1/h(map.a,,report.b)"],
    ["trailing comma", "#v1/h(map.a,"],
    ["empty split", "#v1/h()"],
    ["empty input", "#v1/"],
    ["bad size", "#v1/h(map.a:x,report.b)"],
    ["zero size", "#v1/h(map.a:0,report.b)"],
    ["sizes over 100", "#v1/h(map.a:70,report.b:50,map.c)"],
    ["missing middle size", "#v1/h(map.a:30,report.b,map.c:20)"],
    ["tab without dot", "#v1/map"],
    ["two active marks", "#v1/map.a*~report.b*"],
    ["unescaped paren in id", "#v1/map.a(b"],
    ["size on root", "#v1/map.a:50"],
    ["bad escape", "#v1/map.a%zz"],
    ["trailing junk", "#v1/map.a)x"],
    ["five panes", "#v1/h(map.a,map.b,map.c,map.d,map.e)"],
  ])("rejects %s", (_n, str) => {
    expect(parseLayout(str, table)).toHaveProperty("error")
  })

  it("rejects splits nested past any real layout instead of overflowing the stack", () => {
    const r = parseLayout(`#v1/${"h(".repeat(20000)}map.a`, table)
    expect(r).toHaveProperty("error")
  })

  it("keeps a token named like a registered kind id unknown and round-trips it", () => {
    const str = "#v1/network.x"
    const r = parseLayout(str, table)
    if (!("layout" in r)) throw new Error("expected layout")
    const [ref] = r.unresolved
    expect(ref.id).toBe("x")
    expect(table.tokenOf(ref.kind)).toBeUndefined()
    expect(listPanes(r.layout)[0].tabs[0].ref).toEqual(ref)
    expect(printLayout(r.layout, table)).toBe(str)
  })

  it("accepts four panes", () => {
    const r = parseLayout("#v1/h(map.a,map.b,map.c,map.d)", table)
    expect("layout" in r && listPanes(r.layout)).toHaveLength(4)
  })

  it("keeps unknown tokens and undecodable ids as refs and round-trips them", () => {
    const str = "#v1/h(chart.q~map.bad,report.ok)"
    const r = parseLayout(str, table)
    if (!("layout" in r)) throw new Error("expected layout")
    expect(r.unresolved).toEqual([
      { kind: "chart", id: "q" },
      { kind: "map", id: "bad" },
    ])
    expect(printLayout(r.layout, table)).toBe(str)
  })

  it("never encodes flags and decodes them false", () => {
    const flagged: Layout = {
      root: {
        type: "pane",
        id: "p1",
        active: 0,
        tabs: [{ ...tab("map", "a"), pinned: true, byAssistant: true }],
      },
    }
    expect(printLayout(flagged, table)).toBe("#v1/map.a")
    const r = parseLayout("#v1/map.a", table)
    expect("layout" in r && listPanes(r.layout)[0].tabs[0]).toMatchObject({
      pinned: false,
      byAssistant: false,
    })
  })

  it("registers v1 as the only migrator", () => {
    expect(Object.keys(MIGRATORS)).toEqual(["v1"])
  })
})

describe("registry-backed codec", () => {
  it("maps net to the network kind and checks ids", () => {
    const r = decodeLayout("#v1/net.abc~map.", "p1")
    if (!("layout" in r)) throw new Error("expected layout")
    expect(listPanes(r.layout)[0].tabs.map((t) => t.ref.kind)).toEqual(["network", "map"])
    expect(r.unresolved).toEqual([{ kind: "map", id: "" }])
  })

  it("encodes through the registry tokens", () => {
    expect(encodeLayout(L(pane([["network", "x"]])))).toBe("#v1/net.x")
  })
})
