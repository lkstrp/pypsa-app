/** Workdir downloads that read the door's answer before the browser takes over. */
import { encodeUrlPath } from "@/lib/url-path"
import { redirectOnUnauthorized } from "./client"

/** The door's error body, typed here because the OpenAPI schema omits it. */
export interface DoorErrorBody {
  detail: string
  /** Branch on this, not on `code`. */
  state: string
  /** The file the answer is about, on a chart render's refusal. */
  path?: string | null
  size?: number | null
  run_id?: string | null
  code?: string | null
}

/** The server says the entry has left the tree, missing or with its bytes gone from the store. */
export const isGone = (body: DoorErrorBody) => body.state === "missing" || body.code === "blob_gone"

export type DownloadCheck = { ok: true } | { ok: false; status: number; body: DoorErrorBody }

export const workdirDownloadHref = (projectId: string, path: string) =>
  `/api/v1/projects/${projectId}/workdir/${encodeUrlPath(path)}`

const SCHEME = /^[a-z][a-z0-9+.-]*:/i

/** Where an image written as a path in the project workdir, such as `figures/x.png`, loads
 * from: the workdir route, which serves raster images inline. A `src` that is no such path
 * (`..`, a leading slash, a scheme) stays as written and finds nothing there; the server's
 * path containment is the real guard either way. */
export function workdirImageSrc(src: string, projectId: string | null | undefined): string {
  if (!projectId || !src) return src
  if (SCHEME.test(src) || /^[/#?]/.test(src)) return src
  if (src.split("/").includes("..")) return src
  return workdirDownloadHref(projectId, src)
}

/** Ask the door for `path`, aborting a 2xx before its body so nothing loads into memory. */
export async function checkWorkdirDownload(
  projectId: string,
  path: string,
): Promise<DownloadCheck> {
  const controller = new AbortController()
  const href = workdirDownloadHref(projectId, path)
  const response = await fetch(href, {
    credentials: "include",
    signal: controller.signal,
  })
  if (response.ok) {
    controller.abort()
    return { ok: true }
  }
  redirectOnUnauthorized(response, href)
  const body = (await response.json()) as DoorErrorBody
  return { ok: false, status: response.status, body }
}

/** Hand `href` to the browser's own download, as a plain download link would. */
export function startBrowserDownload(href: string) {
  const link = document.createElement("a")
  link.href = href
  link.download = ""
  document.body.appendChild(link)
  link.click()
  link.remove()
}
