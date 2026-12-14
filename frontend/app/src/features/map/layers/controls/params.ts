/** Writing params through a layer type's schema. */
import type { z } from "zod"

/** Hands `next` to `onParams` if the type's schema accepts it, and says whether it did. */
export function writeParams<P>(
  schema: z.ZodType<P>,
  next: unknown,
  onParams: (params: P) => void,
): boolean {
  const parsed = schema.safeParse(next)
  if (parsed.success) onParams(parsed.data)
  return parsed.success
}

/** A numeric input's text as a number, null for empty, NaN for anything else. */
export const toNumber = (text: string): number | null => (text.trim() === "" ? null : Number(text))
