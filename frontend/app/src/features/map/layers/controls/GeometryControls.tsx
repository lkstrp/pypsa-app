/** The geometry layer's controls: form and value. */
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { GeometryPayload } from "@/features/charts/geo-style"
import { GEOMETRY_FORMS, geometryParams, type GeometryParams } from "../geometry"
import { Field, Section } from "./parts"
import { writeParams } from "./params"

const NONE = "none"
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1)

/** The form choices, with `automatic` naming the form the last render resolved it to. */
function formItems(drawn: string | undefined) {
  return GEOMETRY_FORMS.map((value) => ({
    value,
    label: value === "automatic" && drawn ? `Automatic (${cap(drawn)})` : cap(value),
  }))
}

/** The file's numeric properties, then any drawn feature property holding a number. */
function numericProperties(data: GeometryPayload["data"]): string[] {
  const names = new Set<string>(data.numeric ?? [])
  for (const feature of data.features as {
    properties?: Record<string, unknown> | null
  }[])
    for (const [key, value] of Object.entries(feature.properties ?? {}))
      if (typeof value === "number") names.add(key)
  return [...names]
}

export function GeometryControls({
  params,
  data,
  onParams,
}: {
  params: GeometryParams
  data: GeometryPayload | null
  onParams(next: GeometryParams): void
}) {
  const write = (next: unknown) => writeParams(geometryParams, next, onParams)
  const current = params.query.value
  const properties = data ? numericProperties(data.data) : []
  // A saved value the payload no longer carries stays selectable.
  const names = current && !properties.includes(current) ? [current, ...properties] : properties
  const values = [{ value: NONE, label: "None" }, ...names.map((n) => ({ value: n, label: n }))]
  const forms = formItems(data?.data.form)
  return (
    <>
      <Section title="Shape">
        <Field label="Form">
          <Select
            value={params.form}
            items={forms}
            onValueChange={(v) => v && write({ ...params, form: v })}
          >
            <SelectTrigger aria-label="Form" size="sm" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {forms.map((f) => (
                <SelectItem key={f.value} value={f.value}>
                  {f.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
      </Section>
      <Section title="Values">
        <Field label="Value">
          <Select
            value={current ?? NONE}
            items={values}
            onValueChange={(v) =>
              v &&
              write({
                ...params,
                query: { ...params.query, value: v === NONE ? null : v },
              })
            }
          >
            <SelectTrigger aria-label="Value" size="sm" className="w-full">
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
        </Field>
      </Section>
    </>
  )
}
