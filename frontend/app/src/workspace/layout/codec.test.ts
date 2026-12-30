import { describe, expect, it } from "vitest"
import "../kinds"
import { decodeLayout, encodeLayout, parseLayout, printLayout, type TokenTable } from "./codec"
import { listTabs, type Layout } from "./model"

const table: TokenTable = {
  kindOf: (t) => ({ map: "map", net: "network", report: "report" })[t],
  tokenOf: (k) => ({ map: "map", network: "net", report: "report" })[k],
  resolves: (_k, id) => id !== "bad",
}

const tab = (kind: string, id: string) => ({ ref: { kind, id }, pinned: false, byAssistant: false })
const group = (n: number, tabs: [string, string][], size: number, active = 0) => ({
  id: `g${n}`,
  tabs: tabs.map(([k, i]) => tab(k, i)),
  active,
  size,
})
const L = (...groups: Layout["groups"]): Layout => ({ groups })

const GOLDEN: [string, Layout][] = [
  ["#v2/map.a", L(group(1, [["map", "a"]], 100))],
  [
    "#v2/map.a~net.b*",
    L(
      group(
        1,
        [
          ["map", "a"],
          ["network", "b"],
        ],
        100,
        1,
      ),
    ),
  ],
  ["#v2/map.a,report.b", L(group(1, [["map", "a"]], 50), group(2, [["report", "b"]], 50))],
  [
    "#v2/map.a~net.b:70,report.c",
    L(
      group(
        1,
        [
          ["map", "a"],
          ["network", "b"],
        ],
        70,
      ),
      group(2, [["report", "c"]], 30),
    ),
  ],
  [
    "#v2/map.a,report.b,map.c",
    L(group(1, [["map", "a"]], 34), group(2, [["report", "b"]], 33), group(3, [["map", "c"]], 33)),
  ],
  [
    "#v2/map.a:40,report.b:30,map.c",
    L(group(1, [["map", "a"]], 40), group(2, [["report", "b"]], 30), group(3, [["map", "c"]], 30)),
  ],
]

describe("codec v2", () => {
  it.each(GOLDEN)("prints and parses %s", (str, layout) => {
    expect(printLayout(layout, table)).toBe(str)
    expect(parseLayout(str, table)).toEqual({ layout, unresolved: [], retired: false })
  })

  it("encodes an empty layout as null", () => {
    expect(encodeLayout({ groups: [] })).toBeNull()
  })

  it("accepts a hash without the leading #", () => {
    expect("layout" in parseLayout("v2/map.a", table)).toBe(true)
  })

  it("escapes reserved characters and keeps / . ~ round-trippable", () => {
    const layout = L(
      group(
        1,
        [
          ["map", "a/b.c~d"],
          ["report", "x%,()*:y"],
        ],
        100,
        1,
      ),
    )
    const str = printLayout(layout, table)!
    expect(str).toBe("#v2/map.a/b.c%7Ed~report.x%25%2C%28%29%2A%3Ay*")
    expect(parseLayout(str, table)).toEqual({ layout, unresolved: [], retired: false })
  })

  it.each([
    ["unknown version", "#v9/map.a"],
    ["no version", "#map.a"],
    ["four groups", "#v2/map.a,map.b,map.c,map.d"],
    ["empty group", "#v2/map.a,,map.b"],
    ["trailing comma", "#v2/map.a,"],
    ["empty input", "#v2/"],
    ["bad size", "#v2/map.a:x,report.b"],
    ["zero size", "#v2/map.a:0,report.b"],
    ["sizes over 100", "#v2/map.a:70,report.b:50,map.c"],
    ["missing middle size", "#v2/map.a:30,report.b,map.c:20"],
    ["size on the last group", "#v2/map.a,report.b:50"],
    ["tab without dot", "#v2/map"],
    ["two active marks", "#v2/map.a*~report.b*"],
    ["split syntax", "#v2/h(map.a,report.b)"],
    ["bad escape", "#v2/map.a%zz"],
  ])("rejects %s", (_n, str) => {
    expect(parseLayout(str, table)).toHaveProperty("error")
  })

  it("keeps unknown tokens and undecodable ids as refs and round-trips them", () => {
    const str = "#v2/chart.q~map.bad,report.ok"
    const r = parseLayout(str, table)
    if (!("layout" in r)) throw new Error("expected layout")
    expect(r.unresolved).toEqual([
      { kind: "chart", id: "q" },
      { kind: "map", id: "bad" },
    ])
    expect(printLayout(r.layout, table)).toBe(str)
  })

  it("keeps a token named like a registered kind id unknown and round-trips it", () => {
    const str = "#v2/network.x"
    const r = parseLayout(str, table)
    if (!("layout" in r)) throw new Error("expected layout")
    const [ref] = r.unresolved
    expect(table.tokenOf(ref.kind)).toBeUndefined()
    expect(listTabs(r.layout)[0].ref).toEqual(ref)
    expect(printLayout(r.layout, table)).toBe(str)
  })

  it("never encodes flags and decodes them false", () => {
    const flagged: Layout = {
      groups: [
        {
          id: "g1",
          active: 0,
          size: 100,
          tabs: [{ ...tab("map", "a"), pinned: true, byAssistant: true }],
        },
      ],
    }
    expect(printLayout(flagged, table)).toBe("#v2/map.a")
    const r = parseLayout("#v2/map.a", table)
    expect("layout" in r && listTabs(r.layout)[0]).toMatchObject({
      pinned: false,
      byAssistant: false,
    })
  })
})

describe("layout link limits", () => {
  const tabs = (from: number, n: number) =>
    Array.from({ length: n }, (_, i) => `map.${from + i}`).join("~")

  it.each([
    ["one group", `#v2/${tabs(0, 50)}`],
    ["three groups", `#v2/${tabs(0, 20)},${tabs(20, 20)},${tabs(40, 10)}`],
  ])("accepts 50 tabs in %s", (_n, hash) => {
    const r = parseLayout(hash, table)
    if (!("layout" in r)) throw new Error(r.error)
    expect(listTabs(r.layout)).toHaveLength(50)
  })

  it.each([
    ["one group", `#v2/${tabs(0, 51)}`],
    ["three groups", `#v2/${tabs(0, 20)},${tabs(20, 20)},${tabs(40, 11)}`],
    ["repeats of one tab", `#v2/${Array(51).fill("map.a").join("~")}`],
  ])("refuses 51 tabs in %s", (_n, hash) => {
    expect(parseLayout(hash, table)).toHaveProperty("error")
  })

  it("refuses a fragment over 8,192 characters", () => {
    const hash = (length: number) => "#v2/map.".padEnd(length, "a")
    expect(parseLayout(hash(8192), table)).toHaveProperty("layout")
    expect(parseLayout(hash(8193), table)).toHaveProperty("error")
  })

  it.each([
    ["a v1 link", "#v1/map.a"],
    ["splits nested past any real layout", `#v1/${"h(".repeat(20000)}map.a`],
  ])("refuses %s", (_n, hash) => {
    expect(parseLayout(hash, table)).toHaveProperty("error")
  })
})

describe("registry-backed codec", () => {
  it("maps net to the network kind and checks ids", () => {
    const r = decodeLayout("#v2/net.abc~map.", "p1")
    if (!("layout" in r)) throw new Error("expected layout")
    expect(listTabs(r.layout).map((t) => t.ref.kind)).toEqual(["network", "map"])
    expect(r.unresolved).toEqual([{ kind: "map", id: "" }])
  })

  it("encodes through the registry tokens", () => {
    expect(encodeLayout(L(group(1, [["network", "x"]], 100)))).toBe("#v2/net.x")
  })
})

describe("retired panels", () => {
  const read = (hash: string) => {
    const decoded = decodeLayout(hash, "p1")
    if ("error" in decoded) throw new Error(decoded.error)
    return {
      retired: decoded.retired,
      unresolved: decoded.unresolved,
      groups: decoded.layout.groups.map((g) => ({
        tabs: g.tabs.map((t) => `${t.ref.kind}:${t.ref.id}`),
        active: g.active,
        size: g.size,
      })),
    }
  }

  it("drops a group left empty and shares out its width", () => {
    expect(read("#v2/lib.:30,net.n1")).toEqual({
      retired: true,
      unresolved: [],
      groups: [{ tabs: ["network:n1"], active: 0, size: 100 }],
    })
  })

  it.each([
    ["a surviving active tab", "#v2/lib.~net.a~act.~net.b*", 1],
    ["the next tab when the active one goes", "#v2/net.a~act.*~net.b", 1],
  ])("keeps a mixed group's other tabs, with %s", (_n, hash, active) => {
    expect(read(hash).groups).toEqual([{ tabs: ["network:a", "network:b"], active, size: 100 }])
  })

  it.each(["library", "activity"])("drops a compare holding %s:", (kind) => {
    expect(read(`#v2/cmp.network%3Aa|${kind}%3A~net.a`)).toEqual({
      retired: true,
      unresolved: [],
      groups: [{ tabs: ["network:a"], active: 0, size: 100 }],
    })
  })
})
