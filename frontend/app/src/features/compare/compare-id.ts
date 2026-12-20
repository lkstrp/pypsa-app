import type { SingleDescriptor } from "@/workspace"
import { singleDescriptor, surfaceId } from "@/workspace/surface-id"

const half = (d: SingleDescriptor) => `${d.kind}:${encodeURIComponent(surfaceId(d))}`

/**
 * `<kindA>:<encodeURIComponent(idA)>|<kindB>:<encodeURIComponent(idB)>`, the string the
 * backend's `compare_of` writes (Python `quote` with the same safe set).
 */
export function encodeCompareId(a: SingleDescriptor, b: SingleDescriptor): string {
  return `${half(a)}|${half(b)}`
}

function decodeHalf(part: string, projectId: string): SingleDescriptor | null {
  const at = part.indexOf(":")
  if (at < 1) return null
  try {
    return singleDescriptor(part.slice(0, at), decodeURIComponent(part.slice(at + 1)), projectId)
  } catch {
    return null
  }
}

/** Null for a nested compare, an unknown kind, a surface with itself or anything but two halves. */
export function decodeCompareId(
  raw: string,
  projectId: string,
): { a: SingleDescriptor; b: SingleDescriptor } | null {
  const parts = raw.split("|")
  if (parts.length !== 2) return null
  const a = decodeHalf(parts[0], projectId)
  const b = decodeHalf(parts[1], projectId)
  if (!a || !b || half(a) === half(b)) return null
  return { a, b }
}
