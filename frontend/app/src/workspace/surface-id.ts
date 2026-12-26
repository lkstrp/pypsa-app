import type { SingleDescriptor } from "./kinds"

/** The id a surface goes by outside the URL: the descriptor's own, not the URL-encoded one. */
export function surfaceId(desc: SingleDescriptor): string {
  switch (desc.kind) {
    case "chart":
    case "table":
      return desc.id
    case "report":
      return desc.reportId
    case "network":
      return desc.path
    case "run":
      return desc.runId
    case "inputs":
      return desc.run
    case "map":
      return desc.mapId
    case "file":
      return desc.path
    case "home":
      return ""
  }
}

/** The inverse of `surfaceId`, null for a kind with no such surface (compare included). */
export function singleDescriptor(
  kind: string,
  id: string,
  projectId: string,
): SingleDescriptor | null {
  switch (kind) {
    case "chart":
    case "table":
      return { kind, id, projectId }
    case "report":
      return { kind, reportId: id, projectId }
    case "network":
      return { kind, path: id, projectId }
    case "run":
      return { kind, runId: id, projectId }
    case "inputs":
      return { kind, run: id, projectId }
    case "map":
      return { kind, mapId: id, projectId }
    case "file":
      return { kind, path: id, projectId }
    case "home":
      return { kind, projectId }
    default:
      return null
  }
}
