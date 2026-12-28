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
import type { GeoPayload } from "@/lib/chart-style"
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
  disabled,
}: {
  params: CapacityMapParams
  data: GeoPayload | null
  onParams(next: CapacityMapParams): void
  disabled?: boolean
}) {
  const query = (patch: Partial<CapacityMapParams["query"]>) =>
    writeParams(capacityMapParams, { ...params, query: { ...params.query, ...patch } }, onParams)
  const committed = params.query.bus_carrier ?? ""
  const [bus, setBus] = useState(committed)
  // Show params changed elsewhere, keep uncommitted typing while the committed value is unchanged.
  const [seen, setSeen] = useState(committed)
  if (seen !== committed) {
    setSeen(committed)
    setBus(committed)
  }
  const chosen = params.query.carrier ?? []
  const ticked = new Set(chosen)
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
          {(id) => (
            <Select
              disabled={disabled}
              value={params.query.metric}
              items={METRICS}
              onValueChange={(v) =>
                v && query({ metric: v as CapacityMapParams["query"]["metric"] })
              }
            >
              <SelectTrigger id={id} size="sm" className="w-full">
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
          )}
        </Field>
        <Field label="Bus carrier">
          {(id) => (
            <Input
              id={id}
              disabled={disabled}
              className="h-7 text-xs"
              value={bus}
              onChange={(e) => setBus(e.target.value)}
              onBlur={commitBus}
              onKeyDown={(e) => e.key === "Enter" && !e.nativeEvent.isComposing && commitBus()}
            />
          )}
        </Field>
      </Section>
      {names.length > 0 && (
        <Section title="Carriers">
          <ul className="flex flex-col gap-1">
            {names.map((name) => (
              <li key={name}>
                <label className="flex items-center gap-2 text-xs">
                  <Checkbox
                    disabled={disabled}
                    checked={ticked.has(name)}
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
