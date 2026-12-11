/** The grid layer's controls: band, colormap and value range. */
import { useState } from "react"
import { COLORMAPS } from "@/components/map"
import { FieldError } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { GridPayload } from "@/features/charts/geo-style"
import { gridParams, type GridParams } from "../grid"
import { Field, Section } from "./parts"
import { toNumber, writeParams } from "./params"

const AUTO = "auto"
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

const COLORMAP_ITEMS = [
  { value: AUTO, label: "Auto" },
  ...COLORMAPS.map((c) => ({ value: c, label: cap(c) })),
]

const sameRange = (
  a: readonly (number | null)[] | null | undefined,
  b: readonly (number | null)[] | null | undefined,
) => (a ?? null) === (b ?? null) || (!!a && !!b && a[0] === b[0] && a[1] === b[1])

/** The smallest and largest finite value of the grid. */
function extent(data: GridPayload["data"]): [number, number] | null {
  let low = Infinity
  let high = -Infinity
  for (const row of data.values)
    for (const v of row)
      if (typeof v === "number" && Number.isFinite(v)) {
        low = Math.min(low, v)
        high = Math.max(high, v)
      }
  return low <= high ? [low, high] : null
}

/** `v` to four significant digits in plain digits, so a float32 9.8 reads 9.8 in a number input. */
const roundedPlaceholder = (v: number) => String(Number(v.toPrecision(4)))

export function GridControls({
  params,
  data,
  onParams,
  disabled,
}: {
  params: GridParams
  data: GridPayload | null
  onParams(next: GridParams): void
  disabled?: boolean
}) {
  const write = (next: unknown) => writeParams(gridParams, next, onParams)
  const query = (patch: Partial<GridParams["query"]>) =>
    write({ ...params, query: { ...params.query, ...patch } })
  const saved = params.query.range
  const [low, setLow] = useState(saved ? String(saved[0]) : "")
  const [high, setHigh] = useState(saved ? String(saved[1]) : "")
  const [rangeError, setRangeError] = useState(false)
  // Params changed from elsewhere (a conflict adopting the server draft): show them.
  const [seen, setSeen] = useState(saved)
  if (!sameRange(seen, saved)) {
    setSeen(saved)
    setRangeError(false)
    if (!sameRange(saved, [toNumber(low), toNumber(high)])) {
      setLow(saved ? String(saved[0]) : "")
      setHigh(saved ? String(saved[1]) : "")
    }
  }
  const span = data ? extent(data.data) : null
  const colormap = params.style?.colormap ?? AUTO

  // Ends that are not numbers or put Min above Max keep their text and write nothing.
  // A half-filled range is not written.
  const setRange = (lo: string, hi: string) => {
    setLow(lo)
    setHigh(hi)
    const [a, b] = [toNumber(lo), toNumber(hi)]
    const bad = Number.isNaN(a) || Number.isNaN(b) || (a !== null && b !== null && a > b)
    setRangeError(bad)
    if (bad) return
    if (a === null && b === null) query({ range: null })
    else if (a !== null && b !== null) query({ range: [a, b] })
  }

  return (
    <>
      <Section title="Values">
        <Field label="Band">
          {(id) => (
            <Input
              id={id}
              type="number"
              min={1}
              disabled={disabled}
              placeholder="1"
              className="h-7 text-xs"
              value={params.query.band ?? ""}
              onChange={(e) => query({ band: toNumber(e.target.value) })}
            />
          )}
        </Field>
      </Section>
      <Section title="Color">
        <Field label="Colormap">
          {(id) => (
            <Select
              value={colormap}
              disabled={disabled}
              items={COLORMAP_ITEMS}
              onValueChange={(v) => {
                if (!v) return
                const { colormap: _, ...rest } = params.style ?? {}
                write({
                  ...params,
                  style: v === AUTO ? rest : { ...rest, colormap: v },
                })
              }}
            >
              <SelectTrigger id={id} size="sm" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {COLORMAP_ITEMS.map((c) => (
                  <SelectItem key={c.value} value={c.value}>
                    {c.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </Field>
        {/* A classed grid draws categories, and the backend refuses a range with classes. */}
        {!params.query.classes && (
          <Field label="Range" group>
            <span className="grid grid-cols-1 gap-1">
              <label className="flex min-w-0 items-center gap-2">
                <span className="text-muted-foreground">Min</span>
                <Input
                  type="number"
                  aria-label="Range min"
                  aria-invalid={rangeError || undefined}
                  disabled={disabled}
                  placeholder={span ? roundedPlaceholder(span[0]) : undefined}
                  className="h-7 min-w-0 text-xs"
                  value={low}
                  onChange={(e) => setRange(e.target.value, high)}
                />
              </label>
              <label className="flex min-w-0 items-center gap-2">
                <span className="text-muted-foreground">Max</span>
                <Input
                  type="number"
                  aria-label="Range max"
                  aria-invalid={rangeError || undefined}
                  disabled={disabled}
                  placeholder={span ? roundedPlaceholder(span[1]) : undefined}
                  className="h-7 min-w-0 text-xs"
                  value={high}
                  onChange={(e) => setRange(low, e.target.value)}
                />
              </label>
            </span>
            {rangeError && <FieldError className="mt-1 text-xs">Min is above Max</FieldError>}
          </Field>
        )}
      </Section>
    </>
  )
}
