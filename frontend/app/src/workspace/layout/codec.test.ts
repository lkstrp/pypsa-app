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

  it("does not fold below the group cap", () => {
    const r = parseLayout("#v2/map.a,map.b,map.c", table)
    expect("layout" in r && r.layout.groups).toHaveLength(3)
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

  it("registers v1 and v2 as migrators", () => {
    expect(Object.keys(MIGRATORS)).toEqual(["v1", "v2"])
  })
})

describe("codec v1 links", () => {
  const groupsOf = (hash: string) => {
    const r = parseLayout(hash, table)
    if (!("layout" in r)) throw new Error(`did not parse: ${r.error}`)
    return r.layout.groups.map((g) => ({
      keys: g.tabs.map((t) => `${t.ref.kind}:${t.ref.id}`),
      size: g.size,
      active: g.active,
    }))
  }

  it("decodes a single pane to one group", () => {
    expect(groupsOf("#v1/map.a~net.b*")).toEqual([
      { keys: ["map:a", "network:b"], size: 100, active: 1 },
    ])
  })

  it("decodes each child of an h split to a group, with its size", () => {
    expect(groupsOf("#v1/h(map.a:40,report.b:30,map.c)")).toEqual([
      { keys: ["map:a"], size: 40, active: 0 },
      { keys: ["report:b"], size: 30, active: 0 },
      { keys: ["map:c"], size: 30, active: 0 },
    ])
  })

  it("flattens a nested child into one group in reading order", () => {
    expect(groupsOf("#v1/h(v(map.a~net.b,report.c)58,report.d)")).toEqual([
      { keys: ["map:a", "network:b", "report:c"], size: 58, active: 0 },
      { keys: ["report:d"], size: 42, active: 0 },
    ])
  })

  it("decodes a v split to one group", () => {
    expect(groupsOf("#v1/v(map.a,report.b,map.c)")).toEqual([
      { keys: ["map:a", "report:b", "map:c"], size: 100, active: 0 },
    ])
  })

  it("folds four panes into three groups instead of failing", () => {
    expect(groupsOf("#v1/h(map.a,map.b,map.c,map.d)")).toEqual([
      { keys: ["map:a"], size: 25, active: 0 },
      { keys: ["map:b"], size: 25, active: 0 },
      { keys: ["map:c", "map:d"], size: 50, active: 0 },
    ])
  })

  it("closes a truncated run of closing brackets", () => {
    const full = parseLayout("#v1/h(v(map.a,report.c)58,report.d)", table)
    expect(parseLayout("#v1/h(v(map.a,report.c)58,report.d", table)).toEqual(full)
    expect(parseLayout("#v1/h(v(map.a,report.c", table)).toHaveProperty("layout")
  })

  it("reports unresolved refs", () => {
    const r = parseLayout("#v1/h(chart.q~map.bad,report.ok)", table)
    expect("unresolved" in r && r.unresolved).toEqual([
      { kind: "chart", id: "q" },
      { kind: "map", id: "bad" },
    ])
  })

  it.each([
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
  ])("rejects %s", (_n, str) => {
    expect(parseLayout(str, table)).toHaveProperty("error")
  })

  it("rejects splits nested past any real layout instead of overflowing the stack", () => {
    expect(parseLayout(`#v1/${"h(".repeat(20000)}map.a`, table)).toHaveProperty("error")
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

  it.each([
    ["v2", "#v2/lib.:30,net.n1"],
    ["v1", "#v1/h(lib.:30,net.n1:70)"],
  ])("drops a %s group left empty and shares out its width", (_v, hash) => {
    expect(read(hash)).toEqual({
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
