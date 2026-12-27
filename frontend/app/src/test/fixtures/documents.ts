/** Complete document responses for tests, overriding only what a case exercises. */
import { networkDefinition } from "./charts/test-fixtures"
import type {
  DocumentResponse,
  DocumentVersion,
  MapDocument,
  ReportDocument,
  ResolvedChart,
} from "@/lib/api/types"

const T0 = "2026-08-04T10:00:00Z"

export const versionInfo = (
  number: number,
  over: Partial<DocumentVersion> = {},
): DocumentVersion => ({
  number,
  author: null,
  by_assistant: false,
  chat: null,
  created_at: T0,
  ...over,
})

export function reportDoc(
  over: Partial<Omit<ReportDocument, "body" | "version">> & {
    markdown?: string
    version?: number
  } = {},
): ReportDocument {
  const { markdown = "", version = 1, ...rest } = over
  const id = rest.id ?? "r1"
  return {
    id,
    kind: "report",
    address: `report:${id}`,
    name: "Report",
    slug: "report",
    listed: true,
    project_id: "p1",
    effective_role: "owner",
    created_at: T0,
    updated_at: T0,
    body: { markdown },
    version: versionInfo(version),
    ...rest,
  }
}

export function mapDoc(
  over: Partial<Omit<MapDocument, "version">> & { version?: number } = {},
): MapDocument {
  const { version = 1, ...rest } = over
  const id = rest.id ?? "m1"
  return {
    id,
    kind: "map",
    address: `map:${id}`,
    name: "Map",
    slug: null,
    listed: true,
    project_id: "p1",
    effective_role: "owner",
    created_at: T0,
    updated_at: T0,
    body: { version: 1, layers: [] },
    version: versionInfo(version),
    ...rest,
  }
}

type ItemDocument<K> = Extract<DocumentResponse, { kind: K }>

function itemDoc<K extends "chart" | "table">(
  kind: K,
  id: string,
  version: number,
  body: ItemDocument<K>["body"],
) {
  return {
    id,
    kind,
    address: `${kind}:${id}`,
    name: kind === "chart" ? "Capacity" : "Indicators",
    slug: null,
    listed: true,
    project_id: "p1",
    effective_role: "owner" as const,
    created_at: T0,
    updated_at: T0,
    body,
    version: versionInfo(version),
  }
}

export const chartDoc = ({
  version = 1,
  caption = null,
  definition = networkDefinition("statistics.bar", ["a.nc"]),
}: {
  version?: number
  caption?: string | null
  definition?: ItemDocument<"chart">["body"]["definition"]
} = {}): ItemDocument<"chart"> => itemDoc("chart", "c1", version, { definition, caption })

export const tableDoc = ({
  version = 1,
  caption = null,
  file = "data/costs.csv",
}: {
  version?: number
  caption?: string | null
  file?: string
} = {}): ItemDocument<"table"> =>
  itemDoc("table", "t1", version, {
    definition: {
      source: "table",
      files: [file],
      query: { reduce: {}, filters: {} },
    },
    caption,
  })

export function resolvedChart(over: Partial<ResolvedChart> = {}): ResolvedChart {
  const version = over.version === undefined ? 1 : over.version
  return {
    address: "chart:4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f",
    place: null,
    document_id: "4f0c2a1e-9b7d-4c3a-8e21-5a6b7c8d9e0f",
    version,
    newest: version,
    pinned: false,
    listed: true,
    title: "Installed capacity",
    caption: null,
    definition: networkDefinition("statistics.bar", ["a.record"]),
    frame: {},
    ...over,
  }
}
