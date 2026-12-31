/** The one address of a project file: the app route that answers 307 to the file host. */
import { encodeUrlPath } from "@/lib/url-path"
import type { paths } from "./schema"

type FileQuery = NonNullable<
  paths["/api/v1/projects/{project_id}/files/{path}"]["get"]["parameters"]["query"]
>
type FileAs = NonNullable<FileQuery["as"]>

/** `at` is "" for the current state, "v<N>" or "run:<id>". */
export interface FileTarget {
  at?: string
  as?: FileAs
  /** Ignored by the route, a new value makes the browser ask again for a rewritten file. */
  rev?: string
}

/** The 307 URL, which the app authorizes then redirects to the file host. Usable as an `<img src>` with `as=inline`. */
export function fileHref(
  projectId: string,
  path: string,
  { at, as, rev }: FileTarget = {},
): string {
  const query = new URLSearchParams()
  if (at) query.set("at", at)
  if (as) query.set("as", as)
  if (rev) query.set("rev", rev)
  const qs = query.toString()
  return `/api/v1/projects/${projectId}/files/${encodeUrlPath(path)}${qs ? `?${qs}` : ""}`
}

const SCHEME = /^[a-z][a-z0-9+.-]*:/i

/** The workdir path an image `src` names, without `.` segments, or null for a `..`, leading slash or scheme. */
export function workdirImagePath(src: string): string | null {
  if (!src || SCHEME.test(src) || /^[/#?]/.test(src)) return null
  const segments = src.split("/").filter((segment) => segment !== ".")
  return segments.includes("..") ? null : segments.join("/") || null
}

/** The 307 inline route for a workdir image path, so window-stable tokens hit the browser cache. Other `src` stay as written. */
export function fileImageSrc(src: string, projectId: string | null | undefined): string {
  const path = projectId ? workdirImagePath(src) : null
  return projectId && path ? fileHref(projectId, path, { as: "inline" }) : src
}

/** The file's first `limit` bytes as text, without a cut last line. */
export async function readFileHead(
  projectId: string,
  path: string,
  limit: number,
  signal: AbortSignal,
): Promise<{ text: string; cut: boolean }> {
  const response = await fetch(fileHref(projectId, path, { as: "text" }), { signal })
  if (!response.ok || !response.body) throw new Error(`File read failed: ${response.status}`)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let text = ""
  let read = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) return { text: text + decoder.decode(), cut: false }
    const room = limit - read
    // Streaming decode holds back a character the limit splits.
    text += decoder.decode(value.subarray(0, room), { stream: true })
    read += value.length
    if (value.length > room) break
  }
  await reader.cancel()
  const end = text.lastIndexOf("\n")
  return { text: end < 0 ? text : text.slice(0, end), cut: true }
}
