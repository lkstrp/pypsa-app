import { Kbd } from "@/components/ui/kbd"
import type { ShortcutId } from "./registry"
import { useShortcutLabel } from "./store"

/** A shortcut's current binding as a key cap, following any rebinding. */
export function ShortcutKbd({ id, className }: { id: ShortcutId; className?: string }) {
  const label = useShortcutLabel(id)
  return label ? <Kbd className={className}>{label}</Kbd> : null
}
