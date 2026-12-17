/** Validation of identifiers from the URL before they reach a request path. */
import { useParams } from "react-router"

const SEGMENT = /^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$/

/** The value when it is a safe single path segment, null otherwise. */
export function pathSegment(raw: string | undefined): string | null {
  if (raw === undefined || raw === "." || raw === "..") return null
  return SEGMENT.test(raw) ? raw : null
}

/** A route param read through `pathSegment`; null means render NotFound. */
export function useSegmentParam(name: string): string | null {
  const params = useParams()
  return pathSegment(params[name])
}

/** The batch page's path, with the batch id encoded as one segment. */
export const batchHref = (batch: string) => `/evals/batches/${encodeURIComponent(batch)}`
