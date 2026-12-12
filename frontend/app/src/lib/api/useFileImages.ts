/** Batch-resolve a document's project images to file-host links, re-minting a failed one once. */
import { useCallback, useEffect, useRef, useState } from "react"
import { fileHref, isLinkError, mintLinks, type LinkRequest } from "./project-files"

const request = (path: string): LinkRequest => ({ path, as: "inline", at: "" })

export interface FileImages {
  /** Path to the URL to load it from; absent while the batch is in flight. */
  srcs: Map<string, string>
  /** Re-mints so far per path: key the `<img>` on it, as a re-mint can return the same URL. */
  retries: Map<string, number>
  /** For an `<img onError>`: the first failure of a path re-mints it, the next leaves it broken. */
  onError: (path: string) => Promise<void>
}

export function useFileImages(projectId: string | undefined, paths: string[]): FileImages {
  const [srcs, setSrcs] = useState<Map<string, string>>(new Map())
  const [retries, setRetries] = useState<Map<string, number>>(new Map())
  const requested = useRef(new Set<string>())
  const reminted = useRef(new Set<string>())
  // Bumped when a path leaves, so a mint started before that commits nothing.
  const generation = useRef(new Map<string, number>())
  const tick = useRef(0)
  const bump = (path: string) => generation.current.set(path, ++tick.current)
  // The 307 route re-authorizes on every load, so it is the answer where a mint has none.
  const fallback = useCallback(
    (path: string) => (projectId ? fileHref(projectId, path, { as: "inline" }) : path),
    [projectId],
  )

  const resolve = useCallback(
    async (batch: string[]): Promise<string[]> => {
      if (!projectId || batch.length === 0) return []
      const started = batch.map((path) => generation.current.get(path))
      let answers: Awaited<ReturnType<typeof mintLinks>> = []
      try {
        answers = await mintLinks(projectId, batch.map(request))
      } catch {
        // Every path falls back to the 307 route below.
      }
      const current = batch.filter((path, i) => generation.current.get(path) === started[i])
      if (current.length === 0) return []
      setSrcs((prev) => {
        const next = new Map(prev)
        batch.forEach((path, i) => {
          if (generation.current.get(path) !== started[i]) return
          const answer = answers[i]
          next.set(path, answer && !isLinkError(answer) ? answer.url : fallback(path))
        })
        return next
      })
      return current
    },
    [projectId, fallback],
  )

  const key = [...new Set(paths)].sort().join("\n")
  useEffect(() => {
    requested.current.forEach(bump)
    requested.current.clear()
    reminted.current.clear()
    setSrcs(new Map())
    setRetries(new Map())
  }, [projectId])
  useEffect(() => {
    // A path that left the document starts over when it comes back: fresh mint, fresh retry.
    const current = new Set(key ? key.split("\n") : [])
    const gone = [...requested.current].filter((p) => !current.has(p))
    if (gone.length > 0) {
      gone.forEach((p) => {
        bump(p)
        requested.current.delete(p)
        reminted.current.delete(p)
      })
      setSrcs((prev) => {
        const next = new Map(prev)
        gone.forEach((p) => next.delete(p))
        return next
      })
      setRetries((prev) => {
        const next = new Map(prev)
        gone.forEach((p) => next.delete(p))
        return next
      })
    }
    const fresh = key ? key.split("\n").filter((p) => !requested.current.has(p)) : []
    fresh.forEach((p) => requested.current.add(p))
    void resolve(fresh)
  }, [key, resolve])

  const onError = useCallback(
    async (path: string) => {
      if (reminted.current.has(path)) return
      reminted.current.add(path)
      if ((await resolve([path])).length === 0) return
      setRetries((prev) => new Map(prev).set(path, (prev.get(path) ?? 0) + 1))
    },
    [resolve],
  )

  return { srcs, retries, onError }
}
