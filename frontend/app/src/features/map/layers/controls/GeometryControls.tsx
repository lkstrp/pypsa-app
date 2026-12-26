/** The geometry layer's controls: form and value. */
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { GeometryPayload } from "@/lib/chart-style"
import { geometryParams, type GeometryParams } from "../geometry"
import { Field, Section } from "./parts"
import { writeParams } from "./params"

/** Select values, a property is `prop:<name>` so no property name can pass for another entry. */
const NONE = "none"
const AREA = "measure:area"
const PROP = "prop:"
const encodeProp = (name: string) => `${PROP}${name}`
const decodeProp = (value: string) => {
  if (!value.startsWith(PROP)) throw new Error(`Not a property value: ${value}`)
  return value.slice(PROP.length)
}
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

const FORMS = (["choropleth", "points", "lines"] satisfies GeometryParams["form"][]).map(
  (value) => ({ value, label: cap(value) }),
)

/**
 * The file's numeric properties, then any drawn feature property holding a number.
 * The drawn `measure` column is computed, so it counts only when the file has one too.
 */
function numericProperties(
  data: GeometryPayload["data"],
  measure: GeometryParams["query"]["measure"],
): string[] {
  const names = new Set<string>(data.numeric ?? [])
  for (const feature of data.features as {
    properties?: Record<string, unknown> | null
  }[])
    for (const [key, value] of Object.entries(feature.properties ?? {}))
      if (typeof value === "number" && key !== measure) names.add(key)
  return [...names]
}

export function GeometryControls({
  params,
  data,
  onParams,
  disabled,
}: {
  params: GeometryParams
  data: GeometryPayload | null
  onParams(next: GeometryParams): void
  disabled?: boolean
}) {
  const write = (next: unknown) => writeParams(geometryParams, next, onParams)
  const join = params.query.join
  // A joined layer colours by the joined column, whatever `value` holds.
  const current = join ? join.value : params.query.value
  const measure = join ? null : params.query.measure
  const selected = measure ? AREA : current ? encodeProp(current) : NONE
  const properties = data ? numericProperties(data.data, measure) : []
  // A saved value the payload no longer carries stays selectable.
  const names = current && !properties.includes(current) ? [current, ...properties] : properties
  const shown = join ? [join.value] : names
  // Only drawn polygons have an area.
  const measurable = !join && params.form === "choropleth" && data?.data.geometry === "polygon"
  const values = [
    { value: NONE, label: "None" },
    ...(measure || measurable ? [{ value: AREA, label: "Computed area" }] : []),
    ...shown.map((n) => ({ value: encodeProp(n), label: n })),
  ]
  return (
    <>
      <Section title="Shape">
        <Field label="Form" group stacked>
          <ToggleGroup
            variant="segmented"
            size="sm"
            disabled={disabled}
            value={[params.form]}
            onValueChange={(v) => v[0] && write({ ...params, form: v[0] })}
          >
            {FORMS.map((f) => (
              <ToggleGroupItem key={f.value} value={f.value}>
                {f.label}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </Field>
      </Section>
      <Section title="Values">
        <Field label="Value">
          {(id) => (
            <Select
              value={selected}
              items={values}
              disabled={disabled || !!join}
              onValueChange={(v) => {
                if (!v || v === selected) return
                write({
                  ...params,
                  query: {
                    ...params.query,
                    measure: v === AREA ? "area" : undefined,
                    value: v === NONE || v === AREA ? null : decodeProp(v),
                  },
                })
              }}
            >
              <SelectTrigger id={id} size="sm" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {values.map((o) => (
                  <SelectItem key={o.value} value={o.value}>
                    {o.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </Field>
      </Section>
    </>
  )
}
