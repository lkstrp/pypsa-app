import { DEFS, SHORTCUT_IDS, type ShortcutDef, type ShortcutId } from "@/lib/shortcuts/registry"

/** The registry's ids bucketed by group, in registry order. */
export function shortcutGroups(): { group: ShortcutDef["group"]; ids: ShortcutId[] }[] {
  const groups = new Map<ShortcutDef["group"], ShortcutId[]>()
  for (const id of SHORTCUT_IDS) {
    const g = DEFS[id].group
    groups.set(g, [...(groups.get(g) ?? []), id])
  }
  return [...groups].map(([group, ids]) => ({ group, ids }))
}
