import { useEffect, useLayoutEffect, useRef } from "react"
import { useLocation, useNavigate, useParams } from "react-router"
import { toast } from "@/lib/api/queries"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { openExplorer } from "./actions"
import { normalizeField, resolveLocation, tabKey } from "./codec"
import { requestFocus } from "./focus"
import { kindOf } from "./kinds"
import { decodeLayout, encodeLayout } from "./layout/codec"
import type { Layout } from "./layout/model"
import { activeSlice, useLayoutStore } from "./layout/store"
import { redoLayout, replaceLayout, undoLayout } from "./stage/close"

const UNREADABLE_LAYOUT = "This layout link could not be read"

/** A hash of the layout grammar: `#v<version>/...`. Other hashes are not ours. */
const LAYOUT_HASH = /^#v\d+(\/|$)/

/**
 * The single bridge between the router and the layout store. Mounted under a
 * project's workspace route, whose project it makes the active one.
 *
 * URL to store: a location change that is not our own echo is read. A layout
 * hash is applied as a link, a single-entity path opens that surface, and an
 * unreadable location leaves the stage alone. A location naming a retired panel
 * opens the Explorer instead and is rewritten at once.
 *
 * Store to URL: layout changes are written with `replace`, never mid-drag. After a
 * link or entry location, writes wait for `settled`, so the first write is not
 * the panels' own first layout.
 *
 * Echoes are told apart by remembering the locations we navigated to, in order.
 */
export function UrlSync({ settled = 0 }: { settled?: number }) {
  const navigate = useNavigate()
  const { pathname, search, hash } = useLocation()
  const { projectId } = useParams()
  const location = pathname + search + hash
  const isMobile = useIsMobile()
  // A phone has no layout undo.
  useShortcut("layout.undo", undoLayout, !isMobile)
  useShortcut("layout.redo", redoLayout, !isMobile)

  const current = useRef(location)
  current.current = location
  /** Locations we navigated to, oldest first, not yet seen arriving. */
  const echoes = useRef<string[]>([])
  /** Writes wait while a link or entry location is still settling in. */
  const holding = useRef(false)
  /** The layout that was read in while holding. A later change is a user act, proof the stage is up. */
  const heldLayout = useRef<unknown>(null)
  /** Whether the effect has already rendered with `heldLayout`: the render of the commit that read it may still hold the one before. */
  const heldSeen = useRef(false)
  const seenSettled = useRef(settled)
  /** The layout the stage held when an unreadable location arrived. No write replaces that URL until the layout changes. */
  const unreadableAt = useRef<unknown>(null)
  /** The project this sync last read a location for, so entering one counts as a first layout. */
  const enteredProject = useRef<string | undefined>(undefined)
  /** The layout the project just entered was left with, before the current cap folds or restores it. */
  const parked = useRef<Layout | undefined>(undefined)
  /** The project whose location just read named a retired panel. */
  const retiredFor = useRef<string | null>(null)

  const presentLayout = () => {
    const s = useLayoutStore.getState()
    return activeSlice(s)?.history.present
  }

  // Cleared on unmount so the actions stay inert outside a project workspace.
  useLayoutEffect(() => {
    const store = useLayoutStore.getState()
    parked.current = projectId ? store.projects[projectId]?.history.present : undefined
    store.setActiveProject(projectId ?? null)
    return () => useLayoutStore.getState().setActiveProject(null)
  }, [projectId])

  // URL -> store. Layout effect so the stage never paints a stale frame.
  useLayoutEffect(() => {
    const at = echoes.current.indexOf(location)
    if (at >= 0) {
      echoes.current = echoes.current.slice(at + 1)
      return
    }
    echoes.current = []
    if (!projectId) return
    const store = useLayoutStore.getState()
    const before = presentLayout()
    unreadableAt.current = null
    const entered = enteredProject.current !== projectId
    enteredProject.current = projectId
    // A changed layout, or a project just entered, is followed by a settle. An unchanged layout never settles.
    const hold = (changed: boolean) => {
      holding.current = entered || changed
      heldLayout.current = presentLayout()
      heldSeen.current = false
    }
    /** Keeps the address, holding on entry so the last project's stale layout is never written over it. */
    const keepAddress = () => {
      unreadableAt.current = before
      if (entered) hold(false)
    }

    // The project's own address says nothing new, and applying it would undo a restored fold.
    if (entered && parked.current && encodeLayout(parked.current) === hash) {
      hold(false)
      return
    }

    if (LAYOUT_HASH.test(hash)) {
      const decoded = decodeLayout(hash, projectId)
      if ("error" in decoded) {
        keepAddress()
        toast.error(UNREADABLE_LAYOUT)
        return
      }
      const link = decoded.layout
      if (decoded.retired) retiredFor.current = projectId
      // Retired panels alone say nothing about the stage, which keeps the project's own layout.
      if (!decoded.retired || link.groups.length > 0) {
        let refused = false
        const ranNow = replaceLayout(link, () => {
          if (useLayoutStore.getState().applyLink(link)) return
          refused = true
          toast.error(UNREADABLE_LAYOUT)
        })
        if (refused || !ranNow) {
          keepAddress()
          return
        }
      }
    } else {
      const resolution = resolveLocation(pathname, search, projectId)
      if (resolution.status === "unknown") {
        keepAddress()
        toast.error("This link could not be opened")
        return
      }
      if (resolution.status === "retired") retiredFor.current = projectId
      if (resolution.status === "tab") {
        const { desc, fields } = resolution.tab
        store.open(desc, { fields })
        const kind = kindOf(desc)
        const item = normalizeField(kind, "item", fields.item)
        const section =
          normalizeField(kind, "section", fields.section) ?? kind.defaultSection(undefined)
        if (item && section) requestFocus(tabKey(desc), section, item)
      }
    }
    hold(presentLayout() !== before)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location])

  // Store -> URL.
  const write = (id: string, next: Layout) => {
    const target = `/projects/${encodeURIComponent(id)}${encodeLayout(next) ?? ""}`
    // Navigations commit in a transition, so a pending write counts as the current address.
    if (target === (echoes.current.at(-1) ?? current.current)) return
    try {
      navigate(target, { replace: true })
      echoes.current.push(target)
    } catch (e) {
      // A refused write (replaceState is throttled) is harmless, the next layout change writes again.
      if (!(e instanceof DOMException && e.name === "SecurityError")) throw e
    }
  }

  const layout = useLayoutStore((s) => activeSlice(s)?.history.present)
  useEffect(() => {
    if (settled !== seenSettled.current) {
      seenSettled.current = settled
      holding.current = false
    }
    if (holding.current) {
      if (layout === heldLayout.current) heldSeen.current = true
      else if (heldSeen.current) holding.current = false
    }
    if (holding.current || !projectId || !layout) return
    if (unreadableAt.current !== null && unreadableAt.current === layout) return
    unreadableAt.current = null

    write(projectId, layout)
    // `navigate` is left out on purpose, the effect is driven by the layout and the settle signal.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [layout, settled, projectId])

  // A passive effect, since AppShell's cleanup would close a drawer opened any earlier.
  useEffect(() => {
    const id = retiredFor.current
    if (!id) return
    retiredFor.current = null
    openExplorer(id, isMobile)
    // Not left to the settle signal, which an empty stage never sends.
    const present = presentLayout()
    if (present && present !== unreadableAt.current) write(id, present)
  })

  return null
}
