/** Project files through the file API, as the 307 URL, the batch mint and the browser download. */
import { encodeUrlPath } from "@/lib/url-path"
import { ApiError } from "./errors"
import { api, unwrap } from "./client"
import type { components } from "./schema"

type Schemas = components["schemas"]
export type LinkRequest = Schemas["LinkRequest"]
export type LinkResult = Schemas["LinkResult"]
export type LinkError = Schemas["LinkError"]
export type FileAs = LinkRequest["as"]

/** The error body of the chart routes, typed here because the OpenAPI schema omits it. */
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

export const isLinkError = (item: LinkResult | LinkError): item is LinkError => "status" in item

/** Mint links for `items`, each answer being a link or that item's own error, in request order. */
export async function mintLinks(
  projectId: string,
  items: LinkRequest[],
): Promise<(LinkResult | LinkError)[]> {
  const data = unwrap(
    await api.POST("/api/v1/projects/{project_id}/files/links", {
      params: { path: { project_id: projectId } },
      body: { items },
    }),
  )
  return data.items
}

/** Hand `href` to the browser: its own download, or a new tab for a file to read. */
export function startBrowserDownload(href: string, { newTab = false } = {}) {
  const link = document.createElement("a")
  link.href = href
  if (newTab) {
    link.target = "_blank"
    link.rel = "noopener"
  } else {
    link.download = ""
  }
  document.body.appendChild(link)
  link.click()
  link.remove()
}

/**
 * Mint a file's link and hand it to the browser: a download for `download` and `zip`,
 * a new tab for `text` and `inline`. Returns the error to show, or null once the
 * browser has the link. A failed batch becomes an error of its status.
 */
export async function followLink(
  projectId: string,
  path: string,
  { at = "", as = "download" }: FileTarget = {},
): Promise<LinkError | null> {
  let item: LinkResult | LinkError
  try {
    ;[item] = await mintLinks(projectId, [{ path, at, as }])
  } catch (error) {
    const status = error instanceof ApiError ? error.status : 0
    const detail = error instanceof Error ? error.message : ""
    return {
      path,
      status,
      code: error instanceof ApiError ? (error.code ?? null) : null,
      detail,
    }
  }
  if (isLinkError(item)) return item
  startBrowserDownload(item.url, { newTab: as === "text" || as === "inline" })
  return null
}

/** A download of a file, or of a folder as a zip. */
export const downloadFile = (
  projectId: string,
  path: string,
  { at = "", zip = false }: { at?: string; zip?: boolean } = {},
) => followLink(projectId, path, { at, as: zip ? "zip" : "download" })

/** The run's files are gone from the version it produced, so only the current ones remain. */
export const isRunVersionGone = (error: LinkError) => error.code === "run_version_gone"

/** The words for a mint error, where `detail` is the server's, so only the codes that need a hint get one. */
export function linkErrorText(error: LinkError): string {
  if (error.code === "blob_corrupt")
    return "This file failed its integrity check and was not served."
  if (error.status === 409) return "A run is in progress."
  if (error.status === 503) return error.detail || "File service unavailable. Try again shortly."
  return error.detail || "Download failed. Try again."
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
