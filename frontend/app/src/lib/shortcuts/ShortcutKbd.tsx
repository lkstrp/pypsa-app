import { Kbd } from "@/components/ui/kbd"
import { overlayShortcut } from "@/components/ui/overlay-variants"
import { cn } from "@/lib/utils"
import type { ShortcutId } from "./registry"
import { useShortcutLabel } from "./store"

/** A shortcut's current binding as a key cap, following any rebinding. */
export function ShortcutKbd({ id, className }: { id: ShortcutId; className?: string }) {
  const label = useShortcutLabel(id)
  return label ? <Kbd className={className}>{label}</Kbd> : null
}

/** A shortcut's current binding as the trailing text of a menu or panel row. */
export function MenuShortcut({ id, className }: { id: ShortcutId; className?: string }) {
  const label = useShortcutLabel(id)
  return label ? (
    <span data-slot="menu-shortcut" aria-hidden className={cn(overlayShortcut, className)}>
      {label}
    </span>
  ) : null
}
