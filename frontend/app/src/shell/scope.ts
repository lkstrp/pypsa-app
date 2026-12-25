import { useLocation } from "react-router"

export type PageScope =
  | { kind: "project"; projectId: string }
  | {
      kind: "global"
      title: "All projects" | "Admin" | "Settings" | "Start" | "Not found"
    }

/**
 * What the page on screen belongs to: the current project, or a global page that spans projects.
 * Read from the path, so the shell knows the project before the lazy workspace makes it active.
 */
export function usePageScope(): PageScope {
  const { pathname } = useLocation()
  const first = pathname.split("/").filter(Boolean)
  if (first[0] === "admin") return { kind: "global", title: "Admin" }
  if (first[0] === "settings") return { kind: "global", title: "Settings" }
  if (first.length === 1 && first[0] === "projects")
    return { kind: "global", title: "All projects" }
  if (first[0] === "projects" && first[1] === "new" && first.length === 2)
    return { kind: "global", title: "Start" }
  if (first[0] === "projects" && first[1]) return { kind: "project", projectId: decodeId(first[1]) }
  return { kind: "global", title: first.length === 0 ? "Start" : "Not found" }
}

/** A malformed escape such as `/projects/%` keeps the raw segment, as React Router's own params do. */
function decodeId(segment: string): string {
  try {
    return decodeURIComponent(segment)
  } catch {
    return segment
  }
}
