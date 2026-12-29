import { rendererOf } from "@/workspace/registry"
import { nameFallback } from "@/workspace/stage/surface"
import type { CompareDescriptor } from "./kind"

/** "Compare · A, B", as the backend names the tab. */
export function useCompareName(desc: CompareDescriptor): string {
  const names = [desc.a, desc.b].map((d) => {
    const renderer = rendererOf(d.kind)
    return renderer?.useName(d as never) ?? nameFallback(renderer)
  })
  return `Compare \u00b7 ${names.join(", ")}`
}
