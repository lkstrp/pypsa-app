import { COMPARE_KIND, type CompareDescriptor } from "@/features/compare/kind"
import { FILE_KIND, type FileDescriptor } from "@/features/files/kind"
import { HOME_KIND, type HomeDescriptor } from "@/features/home/kind"
import {
  CHART_KIND,
  TABLE_KIND,
  type ChartItemDescriptor,
  type TableItemDescriptor,
} from "@/features/items/kind"
import { INPUTS_KIND, type InputsDescriptor } from "@/features/inputs/kind"
import { MAP_KIND, type MapDescriptor } from "@/features/map/kind"
import { NETWORK_KIND, type NetworkDescriptor } from "@/features/networks/kind"
import { REPORT_KIND, type ReportDescriptor } from "@/features/reports/kind"
import { RUN_KIND, type RunDescriptor } from "@/features/runs/kind"
import { registerRenderer, rendererOf, type Renderer } from "./registry"
import type { FieldCodec } from "./field-codecs"
import type { FieldDef, TabKind } from "./types"

/** The built-ins with their precise types, for static access (`KINDS.run.Icon`). Runtime lookups go through the registry. */
export const KINDS = {
  chart: { ...CHART_KIND, token: "chart" },
  compare: { ...COMPARE_KIND, token: "cmp" },
  file: { ...FILE_KIND, token: "file" },
  home: { ...HOME_KIND, token: "home" },
  inputs: { ...INPUTS_KIND, token: "inputs" },
  map: { ...MAP_KIND, token: "map" },
  network: { ...NETWORK_KIND, token: "net" },
  report: { ...REPORT_KIND, token: "report" },
  run: { ...RUN_KIND, token: "run" },
  table: { ...TABLE_KIND, token: "table" },
} as const

for (const renderer of Object.values(KINDS)) registerRenderer(renderer as unknown as Renderer)

/** Named from the descriptor types, not derived from `KINDS`, which would be circular. */
/** Every kind but compare, which holds two of these (so a compare cannot nest). */
export type SingleDescriptor =
  | ChartItemDescriptor
  | FileDescriptor
  | HomeDescriptor
  | InputsDescriptor
  | MapDescriptor
  | NetworkDescriptor
  | ReportDescriptor
  | RunDescriptor
  | TableItemDescriptor

export type TabDescriptor = SingleDescriptor | CompareDescriptor

export type TabKindId = TabDescriptor["kind"]

/** The descriptor shape of one kind. */
export type DescriptorOf<K extends TabKindId> = Extract<TabDescriptor, { kind: K }>

type Kinds = (typeof KINDS)[TabKindId]
type SectionFields<K> = K extends { sections: readonly (infer S)[] }
  ? S extends { fields: readonly (infer F)[] }
    ? F
    : never
  : never
type KindFields<K> = K extends { fields: readonly (infer F)[] } ? F : never

/** Every field name any kind or section declares. */
export type FieldName = KindFields<Kinds> | SectionFields<Kinds> extends infer F
  ? F extends { name: infer N extends string }
    ? N
    : never
  : never

type FieldOf<N extends string> = Extract<KindFields<Kinds> | SectionFields<Kinds>, { name: N }>

/** The value type of a field, inferred from its codec (the default is `as const`-narrowed to a literal). */
export type FieldValue<N extends FieldName> =
  FieldOf<N> extends { codec: FieldCodec<infer T> } ? T : never

type KindSections<K> = K extends { sections: readonly (infer S)[] } ? S : never
type ScratchSections = Extract<KindSections<Kinds>, { scratch: unknown }>

/** The ids of the sections that declare scratch. */
export type ScratchSection = ScratchSections extends infer S
  ? S extends { id: infer I extends string }
    ? I
    : never
  : never

/** The scratch type of one section, from its declared `initial`. */
export type ScratchOf<S extends ScratchSection> =
  Extract<ScratchSections, { id: S }> extends { scratch: { initial: infer T } } ? T : never

export function kindOf(desc: TabDescriptor): TabKind {
  return rendererOf(desc.kind)!
}

/** Kind-owned fields, then each section's in order. */
export function allFields(kind: TabKind): readonly FieldDef[] {
  return [...kind.fields, ...kind.sections.flatMap((s) => s.fields)]
}

export function fieldOf(kind: TabKind, name: string): FieldDef | undefined {
  return allFields(kind).find((f) => f.name === name)
}
