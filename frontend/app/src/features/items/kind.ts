import { lazy } from "react"
import { ChartColumn, Table2 } from "lucide-react"
import { useDocument } from "@/lib/api/queries"
import type { TabKind } from "@/workspace"

/** The document kinds that open as a tab of their own. */
export type ItemKind = "chart" | "table"

export type ChartItemDescriptor = { kind: "chart"; projectId: string; id: string }
export type TableItemDescriptor = { kind: "table"; projectId: string; id: string }

type Descriptor<K extends ItemKind> = { kind: K; projectId: string; id: string }

const content = lazy(() => import("./ItemTab"))

const itemKind = <K extends ItemKind>(id: K, segment: `${K}s`, Icon: TabKind["Icon"]) =>
  ({
    id,
    segment,
    noun: id,
    opensBeside: true,
    isDescriptor: (v: unknown): v is Descriptor<K> =>
      !!v &&
      typeof v === "object" &&
      (v as { kind?: unknown }).kind === id &&
      typeof (v as { id?: unknown }).id === "string" &&
      typeof (v as { projectId?: unknown }).projectId === "string",
    key: (desc: Descriptor<K>) => desc.id,
    encodeId: (desc: Descriptor<K>) => desc.id,
    decodeId: (raw: string, projectId: string): Descriptor<K> | null => {
      const docId = raw.endsWith("/") ? raw.slice(0, -1) : raw
      return docId && !docId.includes("/") ? { kind: id, projectId, id: docId } : null
    },
    fields: [],
    sections: [],
    defaultSection: () => undefined,
    content,
    inspector: [],
    Icon,
    useName: (desc: Descriptor<K>) =>
      useDocument(desc.projectId, desc.id, { throwOnError: false }).data?.name,
    useOwner: (desc: Descriptor<K>) => ({
      projectId: useDocument(desc.projectId, desc.id).data?.project_id,
    }),
    references: false,
  }) as const satisfies TabKind<Descriptor<K>>

export const CHART_KIND = itemKind("chart", "charts", ChartColumn)
export const TABLE_KIND = itemKind("table", "tables", Table2)
