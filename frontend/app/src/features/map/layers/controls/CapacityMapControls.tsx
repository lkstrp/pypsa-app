/** The capacity map's controls: bus carrier, carriers and metric. */
import { useState } from "react"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { GeoPayload } from "@/features/charts/geo-style"
import { capacityMapParams, type CapacityMapParams } from "../capacity-map"
import { Field, Section } from "./parts"
import { writeParams } from "./params"

const METRICS = [
  { value: "optimal_capacity", label: "Optimal capacity" },
  { value: "installed_capacity", label: "Installed capacity" },
]

export function CapacityMapControls({
  params,
  data,
  onParams,
}: {
  params: CapacityMapParams
  data: GeoPayload | null
  onParams(next: CapacityMapParams): void
}) {
  const query = (patch: Partial<CapacityMapParams["query"]>) =>
    writeParams(capacityMapParams, { ...params, query: { ...params.query, ...patch } }, onParams)
  const [bus, setBus] = useState(params.query.bus_carrier ?? "")
  const chosen = params.query.carrier ?? []
  const labels = new Map(
    Object.entries(data?.carriers ?? {}).map(([name, c]) => [name, c.nice_name || name]),
  )
  // `choices` holds every carrier before the selection; a saved carrier the payload no
  // longer carries stays listed.
  const names = [...new Set([...(data?.data.choices ?? []), ...labels.keys(), ...chosen])]

  // Committed on blur or Enter: a half-typed carrier would render (and fail) per keystroke.
  const commitBus = () => {
    const next = bus.trim() || null
    if (next !== (params.query.bus_carrier ?? null)) query({ bus_carrier: next })
  }

  const toggle = (name: string, on: boolean) => {
    const next = on ? [...chosen, name] : chosen.filter((c) => c !== name)
    query({ carrier: next.length ? next : null })
  }

  return (
    <>
      <Section title="Values">
        <Field label="Metric">
          <Select
            value={params.query.metric}
            items={METRICS}
            onValueChange={(v) => v && query({ metric: v as CapacityMapParams["query"]["metric"] })}
          >
            <SelectTrigger aria-label="Metric" size="sm" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {METRICS.map((m) => (
                <SelectItem key={m.value} value={m.value}>
                  {m.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        <Field label="Bus carrier">
          <Input
            aria-label="Bus carrier"
            className="h-7 text-xs"
            value={bus}
            onChange={(e) => setBus(e.target.value)}
            onBlur={commitBus}
            onKeyDown={(e) => e.key === "Enter" && commitBus()}
          />
        </Field>
      </Section>
      {names.length > 0 && (
        <Section title="Carriers">
          <ul className="flex flex-col gap-1">
            {names.map((name) => (
              <li key={name}>
                <label className="flex items-center gap-2 text-xs">
                  <Checkbox
                    checked={chosen.includes(name)}
                    onCheckedChange={(on) => toggle(name, on)}
                  />
                  {labels.get(name) ?? name}
                </label>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </>
  )
}
