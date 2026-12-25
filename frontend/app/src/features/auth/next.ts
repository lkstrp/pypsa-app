/**
 * Keep post-login redirects on this origin. Parsed rather than pattern-matched:
 * the URL parser is what turns `/\evil.com` into a protocol-relative URL, so
 * asking it for the origin closes every spelling of that at once.
 * The result is parsed again because resolving dot segments can leave a
 * pathname starting with `//`.
 */
export function safeNext(next: string | null): string {
  if (!next) return "/"
  try {
    const url = new URL(next, window.location.origin)
    if (url.origin !== window.location.origin) return "/"
    const path = url.pathname + url.search + url.hash
    return new URL(path, window.location.origin).origin === window.location.origin ? path : "/"
  } catch {
    return "/"
  }
}
