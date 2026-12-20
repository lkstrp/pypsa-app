import type { SingleDescriptor } from "./kinds"

/** The id a surface goes by outside the URL: the descriptor's own, not the URL-encoded one. */
export function surfaceId(desc: SingleDescriptor): string {
  switch (desc.kind) {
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
    case "home":
    case "library":
    case "activity":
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
    case "home":
    case "library":
    case "activity":
      return { kind, projectId }
    default:
      return null
  }
}
