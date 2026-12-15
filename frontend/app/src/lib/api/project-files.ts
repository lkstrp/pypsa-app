/** The one address of a project file: the app route that answers 307 to the file host. */
import { encodeUrlPath } from "@/lib/url-path"
import type { paths } from "./schema"

type FileQuery = NonNullable<
  paths["/api/v1/projects/{project_id}/files/{path}"]["get"]["parameters"]["query"]
>
export type FileAs = NonNullable<FileQuery["as"]>

/** `at` is "" for the current state, "v<N>" or "run:<id>". */
export interface FileTarget {
  at?: string
  as?: FileAs
}

/** The 307 URL, which the app authorizes then redirects to the file host. Usable as an `<img src>` with `as=inline`. */
export function fileHref(projectId: string, path: string, { at, as }: FileTarget = {}): string {
  const query = new URLSearchParams()
  if (at) query.set("at", at)
  if (as) query.set("as", as)
  const qs = query.toString()
  return `/api/v1/projects/${projectId}/files/${encodeUrlPath(path)}${qs ? `?${qs}` : ""}`
}

const SCHEME = /^[a-z][a-z0-9+.-]*:/i

/** The workdir path an image `src` names, or null for a `..`, leading slash or scheme. */
export function workdirImagePath(src: string): string | null {
  if (!src || SCHEME.test(src) || /^[/#?]/.test(src)) return null
  return src.split("/").includes("..") ? null : src
}

/** The 307 inline route for a workdir image path, so window-stable tokens hit the browser cache. Other `src` stay as written. */
export function fileImageSrc(src: string, projectId: string | null | undefined): string {
  const path = projectId ? workdirImagePath(src) : null
  return projectId && path ? fileHref(projectId, path, { as: "inline" }) : src
}
