import { rendererOf } from "@/workspace/registry"
import type { CompareDescriptor } from "./kind"

/** "Compare · A, B", as the backend names the tab. */
export function useCompareName(desc: CompareDescriptor): string {
  const names = [desc.a, desc.b].map((d) => rendererOf(d.kind)?.useName(d as never) ?? d.kind)
  return `Compare \u00b7 ${names.join(", ")}`
}
