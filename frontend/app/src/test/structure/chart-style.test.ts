import { readdirSync, readFileSync } from "node:fs"
import { dirname, join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

import { describe, expect, it } from "vitest"

import { stringLiterals } from "./source"

const SRC = join(dirname(fileURLToPath(import.meta.url)), "..", "..")

const NAMED_COLORS = new Set([
  "aliceblue",
  "antiquewhite",
  "aqua",
  "aquamarine",
  "azure",
  "beige",
  "bisque",
  "black",
  "blanchedalmond",
  "blue",
  "blueviolet",
  "brown",
  "burlywood",
  "cadetblue",
  "chartreuse",
  "chocolate",
  "coral",
  "cornflowerblue",
  "cornsilk",
  "crimson",
  "cyan",
  "darkblue",
  "darkcyan",
  "darkgoldenrod",
  "darkgray",
  "darkgreen",
  "darkgrey",
  "darkkhaki",
  "darkmagenta",
  "darkolivegreen",
  "darkorange",
  "darkorchid",
  "darkred",
  "darksalmon",
  "darkseagreen",
  "darkslateblue",
  "darkslategray",
  "darkslategrey",
  "darkturquoise",
  "darkviolet",
  "deeppink",
  "deepskyblue",
  "dimgray",
  "dimgrey",
  "dodgerblue",
  "firebrick",
  "floralwhite",
  "forestgreen",
  "fuchsia",
  "gainsboro",
  "ghostwhite",
  "gold",
  "goldenrod",
  "gray",
  "green",
  "greenyellow",
  "grey",
  "honeydew",
  "hotpink",
  "indianred",
  "indigo",
  "ivory",
  "khaki",
  "lavender",
  "lavenderblush",
  "lawngreen",
  "lemonchiffon",
  "lightblue",
  "lightcoral",
  "lightcyan",
  "lightgoldenrodyellow",
  "lightgray",
  "lightgreen",
  "lightgrey",
  "lightpink",
  "lightsalmon",
  "lightseagreen",
  "lightskyblue",
  "lightslategray",
  "lightslategrey",
  "lightsteelblue",
  "lightyellow",
  "lime",
  "limegreen",
  "linen",
  "magenta",
  "maroon",
  "mediumaquamarine",
  "mediumblue",
  "mediumorchid",
  "mediumpurple",
  "mediumseagreen",
  "mediumslateblue",
  "mediumspringgreen",
  "mediumturquoise",
  "mediumvioletred",
  "midnightblue",
  "mintcream",
  "mistyrose",
  "moccasin",
  "navajowhite",
  "navy",
  "oldlace",
  "olive",
  "olivedrab",
  "orange",
  "orangered",
  "orchid",
  "palegoldenrod",
  "palegreen",
  "paleturquoise",
  "palevioletred",
  "papayawhip",
  "peachpuff",
  "peru",
  "pink",
  "plum",
  "powderblue",
  "purple",
  "rebeccapurple",
  "red",
  "rosybrown",
  "royalblue",
  "saddlebrown",
  "salmon",
  "sandybrown",
  "seagreen",
  "seashell",
  "sienna",
  "silver",
  "skyblue",
  "slateblue",
  "slategray",
  "slategrey",
  "snow",
  "springgreen",
  "steelblue",
  "tan",
  "teal",
  "thistle",
  "tomato",
  "transparent",
  "turquoise",
  "violet",
  "wheat",
  "white",
  "whitesmoke",
  "yellow",
  "yellowgreen",
])

const STYLE_KEYS =
  "fontSize|fontWeight|fontFamily|lineHeight|borderWidth|borderRadius|opacity|symbolSize|curveness|textBorderWidth|gapWidth|itemWidth|itemHeight|itemGap|barMaxWidth|shadowBlur"

const HEX = /#[0-9a-fA-F]{3,8}\b/
const COLOR_CALL = /\b(rgba?|hsl|oklch|oklab)\(/
const NUMERIC_KEY = new RegExp(`\\b(${STYLE_KEYS})\\s*:\\s*-?\\d`)
const DASH_TYPE = /\btype\s*:\s*["'](dashed|dotted)["']/
const RGB_ARRAY = /\[\s*(?:\d{1,3}\s*,\s*){2,3}\d{1,3}\s*\]/g
const STYLE_CONST =
  /\b(?:[A-Z][A-Z0-9_]*)?(OPACITY|ALPHA|TINT|HALO|CASING|BLUR|RADIUS|STROKE|WASH|SHADE)\s*=\s*-?[\d.]/

function isByteArray(arr: string): boolean {
  return arr
    .slice(1, -1)
    .split(",")
    .every((n) => Number(n) <= 255)
}

/** The source with comments blanked, line structure kept. */
function stripComments(text: string): string {
  return text
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "))
    .replace(/^(\s*)\/\/.*$/gm, "$1")
    .replace(/(\s)\/\/ .*$/gm, "$1")
}

/** Style literals a chart compiler names itself, as `path:line: rule`. Comments are skipped. */
export function styleLiterals(rel: string, text: string): string[] {
  if (!/\.ts$/.test(rel) || /\.test\.ts$/.test(rel)) return []
  const isMap = rel.startsWith("features/map/layers/") || rel === "components/map/layers.ts"
  const out: string[] = []
  stripComments(text)
    .split("\n")
    .forEach((line, i) => {
      const at = `${rel}:${i + 1}`
      if (HEX.test(line)) out.push(`${at}: hex colour`)
      if (stringLiterals(line).some((t) => COLOR_CALL.test(t))) out.push(`${at}: colour function`)
      if (stringLiterals(line).some((s) => NAMED_COLORS.has(s.toLowerCase())))
        out.push(`${at}: named colour`)
      if (NUMERIC_KEY.test(line)) out.push(`${at}: numeric style key`)
      if (DASH_TYPE.test(line)) out.push(`${at}: dash type`)
      if (STYLE_CONST.test(line)) out.push(`${at}: style constant`)
      if (isMap && (line.match(RGB_ARRAY) ?? []).some(isByteArray)) out.push(`${at}: rgb array`)
    })
  return out
}

function walk(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = join(dir, e.name)
    return e.isDirectory() ? walk(full) : [full]
  })
}

/** Directories whose compilers read every style value from the style object. */
const SCOPES = ["features/charts/compilers", "features/map/layers"]
const SCOPE_FILES = ["components/map/layers.ts"]

const scoped = [
  ...SCOPES.flatMap((dir) =>
    walk(join(SRC, dir)).map((file) => relative(SRC, file).split(sep).join("/")),
  ),
  ...SCOPE_FILES,
]

describe("chart style rule", () => {
  it("keeps style literals out of the compilers", () => {
    const found = scoped.flatMap((rel) => styleLiterals(rel, readFileSync(join(SRC, rel), "utf8")))
    expect(found).toEqual([])
  })

  describe("helpers", () => {
    const v = (t: string) => styleLiterals("features/charts/compilers/x.ts", t)

    it("flags colours, style keys and style constants", () => {
      expect(v(`const a = { color: "#fff" }`)).toHaveLength(1)
      expect(v(`const a = { fontSize: 12 }`)).toHaveLength(1)
      expect(v(`const a = "rosybrown"`)).toHaveLength(1)
      expect(v(`const a = { fill: "transparent" }`)).toHaveLength(1)
      expect(v(`const c = "rgba(0, 0, 0, 0.5)"`)).toHaveLength(1)
      expect(v(`const a = { type: "dashed" }`)).toHaveLength(1)
      expect(v(`const FILL_OPACITY = 0.09`)).toHaveLength(1)
      expect(v(`const TINT = 0.4`)).toHaveLength(1)
    })

    it("passes values read from the style object and layout geometry", () => {
      expect(v(`const a = { fontSize: style.font.text }`)).toEqual([])
      expect(v(`const a = { grid: { left: 12 } }`)).toEqual([])
      expect(v(`const ROW_PX = 24`)).toEqual([])
      expect(v(`function rgb(hex: string) { return parse(hex) }`)).toEqual([])
      expect(v(`// color: "#fff"\nconst a = 1`)).toEqual([])
    })

    it("flags RGB arrays in map files only", () => {
      const m = (t: string) => styleLiterals("features/map/layers/x.ts", t)
      expect(m(`const W = [255, 255, 255]`)).toHaveLength(1)
      expect(m(`const C = [0, 0, 0, 0]`)).toHaveLength(1)
      expect(m(`const a = [1, 2]`)).toEqual([])
      expect(m(`const a = [1, 2, 300]`)).toEqual([])
      expect(v(`const W = [255, 255, 255]`)).toEqual([])
    })

    it("names the file, line and rule", () => {
      expect(v(`const a = 1\nconst b = { opacity: 0.5 }`)).toEqual([
        "features/charts/compilers/x.ts:2: numeric style key",
      ])
    })

    it("skips test files", () => {
      expect(styleLiterals("features/charts/compilers/x.test.ts", `"#fff"`)).toEqual([])
    })
  })
})
