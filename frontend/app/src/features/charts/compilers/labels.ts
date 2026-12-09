/** Label factories, so the gallery can tell a house formatter from a bespoke one. */
import { formatNumber, formatQuantity, formatShare, type AxisScale } from "../format"

const HOUSE = Symbol("house formatter")

/** Marks `fn` as a house formatter and returns it, so the mark survives option spreads. */
export function house<F extends (...args: never[]) => unknown>(fn: F): F {
  ;(fn as F & { [HOUSE]?: true })[HOUSE] = true
  return fn
}

/** Whether `value` is a function built through `house`. */
export const isHouseFormatter = (value: unknown): boolean =>
  typeof value === "function" && (value as { [HOUSE]?: true })[HOUSE] === true

/** A name as it is shown: an id, or a param carrying a `name`, through `nameFor`. */
export function nameLabel(
  nameFor: (id: string) => string,
): (p: string | { name: string }) => string {
  return house((p) => nameFor(typeof p === "string" ? p : p.name))
}

type Picked<P, T> = T | ((p: P) => T)
const pick = <P, T>(from: Picked<P, T>, p: P): T =>
  typeof from === "function" ? (from as (p: P) => T)(p) : from

/** `formatQuantity` of the picked number, empty when not finite. */
export function quantityLabel<P = number | string>(
  unit: Picked<P, string | null | undefined>,
  valueOf: (p: P) => number | null | undefined = (p) => Number(p),
  opts: { signed?: boolean } = {},
): (p: P) => string {
  return house((p) => {
    const value = valueOf(p)
    if (typeof value !== "number" || !Number.isFinite(value)) return ""
    const text = formatQuantity(value, pick(unit, p))
    return opts.signed && value > 0 ? `+${text}` : text
  })
}

/** A tick or bare value label in an axis's shared scale. */
export function scaleLabel<P = number>(
  scale: AxisScale | (() => AxisScale),
  valueOf: (p: P) => number | null | undefined = (p) => p as number,
): (p: P) => string {
  return house((p) => {
    const value = valueOf(p)
    if (typeof value !== "number") return ""
    const at = typeof scale === "function" ? scale() : scale
    return formatNumber(value / at.divisor)
  })
}

/** The number at a label param's `value`, slot 0 of a pair, else NaN. */
const amountOf = (p: { value?: unknown }): number => {
  const value = Array.isArray(p.value) ? p.value[0] : p.value
  return typeof value === "number" ? value : Number.NaN
}

/** A name and its `{amount|}` rich part, with a `{share|}` part when `total` is given. */
export function nameAmountLabel(
  nameOf: (name: string) => string,
  unit: string | null | undefined,
  opts: { total?: number; clip?: (name: string) => string } = {},
): (p: { name: string; value?: unknown }) => string {
  return house((p) => {
    const name = (opts.clip ?? ((n: string) => n))(nameOf(p.name))
    const value = amountOf(p)
    const amount = `{amount|${formatQuantity(value, unit)}}`
    if (opts.total === undefined) return `${name} ${amount}`
    const share = opts.total > 0 ? formatShare((100 * value) / opts.total) : ""
    return `${name}  ${amount} {share|${share}}`
  })
}

/** The width of `text` at `size` px, estimated from its length: the house font averages about half an em a glyph. */
export const textWidth = (text: string, size: number): number => text.length * size * 0.55

/**
 * `name` on at most `lines` lines of `room` px: as many words as fit on each, the last line cut
 * with an ellipsis when the rest overflows it. A word wider than the room is left whole for
 * ECharts' own truncation.
 */
export function wrapLabel(name: string, room: number, lines: number, size: number): string {
  if (!Number.isFinite(room) || textWidth(name, size) <= room) return name
  const words = name.split(" ")
  const out: string[] = []
  let next = 0
  while (next < words.length && out.length < lines - 1) {
    let line = words[next++]
    while (next < words.length && textWidth(`${line} ${words[next]}`, size) <= room)
      line = `${line} ${words[next++]}`
    out.push(line)
  }
  if (next < words.length) {
    let rest = words.slice(next).join(" ")
    if (textWidth(rest, size) > room) {
      while (rest.length > 1 && textWidth(`${rest}…`, size) > room)
        rest = rest.replace(/.$/su, "").trimEnd() // a code point, never half a surrogate pair
      rest = `${rest}…`
    }
    out.push(rest)
  }
  return out.join("\n")
}

/** A node's name, shaped by `shape` (wrapped to its room), with its `{amount|}` on a row of its own. */
export function stackedAmountLabel(
  nameOf: (name: string) => string,
  unit: string | null | undefined,
  shape: (name: string) => string = (name) => name,
): (p: { name: string; value?: unknown }) => string {
  return house((p) => {
    const value = amountOf(p)
    const amount = Number.isFinite(value) ? `\n{amount|${formatQuantity(value, unit)}}` : ""
    return `${shape(nameOf(p.name))}${amount}`
  })
}

/** A share of a whole as a cell letters it: `23%`, `4.5%`. */
const cellShare = (value: unknown, total: number): string => {
  if (typeof value !== "number" || !(total > 0)) return ""
  const share = value / total
  return `${(100 * share).toFixed(share >= 0.1 ? 0 : 1)}%`
}

/** A cell's name with its amount and its share of `total` on a second `{amount|}` row. */
export function cellLabel(
  nameOf: (name: string) => string,
  unit: string | null | undefined,
  total: number,
): (p: { name: string; value?: unknown }) => string {
  return house((p) => {
    const value = amountOf(p)
    const amount = Number.isFinite(value) ? formatQuantity(value, unit) : ""
    return `${nameOf(p.name)}\n{amount|${amount} · ${cellShare(value, total)}}`
  })
}

/** A group header: its name and its `{share|}` of `total`. */
export function headerLabel(
  nameOf: (name: string) => string,
  total: number,
): (p: { name: string; value?: unknown }) => string {
  return house((p) => `${nameOf(p.name)}  {share|${cellShare(amountOf(p), total)}}`)
}
