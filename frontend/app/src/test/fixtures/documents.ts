/** Complete document responses for tests, overriding only what a case exercises. */
import type { DocumentVersion, MapDocument, ReportDocument } from "@/lib/api/types"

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
    project_id: "p1",
    effective_role: "owner",
    created_at: T0,
    updated_at: T0,
    body: { version: 1, layers: [] },
    version: versionInfo(version),
    ...rest,
  }
}
