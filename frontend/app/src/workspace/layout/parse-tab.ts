/** Reading a stored tab, shared by the group format and the retired tree. */
import { isRecord } from "@/lib/persisted"
import type { Tab } from "./model"

export const isString = (v: unknown): v is string => typeof v === "string" && v !== ""

export function parseTab(raw: unknown): Tab | null {
  if (!isRecord(raw) || !isRecord(raw.ref)) return null
  const { kind, id } = raw.ref
  if (!isString(kind) || typeof id !== "string") return null
  return {
    ref: { kind, id },
    pinned: raw.pinned === true,
    byAssistant: raw.byAssistant === true,
  }
}
