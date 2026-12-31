const isDotSegment = (segment: string): boolean => segment === "." || segment === ".."

export const hasDotSegment = (path: string): boolean => path.split("/").some(isDotSegment)

/**
 * Percent-encode a path's segments individually, keeping the slashes between
 * them literal. Every place a workdir- or run-output-relative path (which can
 * itself contain slashes, for a nested file) becomes part of a URL needs this
 * instead of a plain `encodeURIComponent`, which would also escape those
 * slashes into `%2F`, a form the server-side route does not expect.
 *
 * A `.` or `..` segment is encoded twice, because a browser resolves `%2e%2e`
 * like `..` and would leave the route.
 */
export const encodeUrlPath = (path: string): string =>
  path
    .split("/")
    .map((segment) =>
      isDotSegment(segment)
        ? segment.replaceAll(".", "%252e")
        : // `encodeURIComponent` throws on a lone surrogate, and this runs during render.
          encodeURIComponent(segment.replace(/\p{Surrogate}/gu, "\uFFFD")),
    )
    .join("/")

/** Percent-decoding that leaves a malformed escape as typed rather than throwing on a hand-edited URL. */
export function decodeUrlPath(value: string): string {
  try {
    return decodeURIComponent(value)
  } catch (e) {
    if (e instanceof URIError) return value
    throw e
  }
}
