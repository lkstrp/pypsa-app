/** The Project and Runs panels left the stage, but links and stored layouts may still name them. */
import { listTabs, normalize, type Layout, type SurfaceRef } from "./model"

/** Their kinds, which are also their path segments. */
export const RETIRED_KINDS: readonly string[] = ["library", "activity"]
/** Their link tokens, which no renderer owns any more, so a parsed tab carries one as its kind. */
const RETIRED_TOKENS: readonly string[] = ["lib", "act"]

/** A retired panel, or a compare holding one as either half (`<kind>:<id>|<kind>:<id>`). */
export function isRetired({ kind, id }: SurfaceRef): boolean {
  if (RETIRED_KINDS.includes(kind) || RETIRED_TOKENS.includes(kind)) return true
  return kind === "compare" && id.split("|").some((h) => RETIRED_KINDS.includes(h.split(":")[0]))
}

/** The layout without its retired tabs and the groups they leave empty. */
export function dropRetired(layout: Layout): { layout: Layout; dropped: boolean } {
  if (!listTabs(layout).some((t) => isRetired(t.ref))) return { layout, dropped: false }
  const groups = layout.groups.map((g) => ({
    ...g,
    tabs: g.tabs.filter((t) => !isRetired(t.ref)),
    active: g.active - g.tabs.slice(0, g.active).filter((t) => isRetired(t.ref)).length,
  }))
  return { layout: normalize({ groups }), dropped: true }
}
