import { Component, Suspense, useEffect, useMemo, useRef, type ReactNode } from "react"
import { retain } from "./attention"
import { kindOf, type TabDescriptor } from "./kinds"
import { tabKey } from "./codec"
import { listPanes } from "./layout/model"
import { descOf, useLayoutStore } from "./layout/store"

/** Contains a failing watcher so it cannot take the frame down. */
class WatchBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? null : this.props.children
  }
}

/**
 * One kind-declared `Watch` per distinct open tab of the active project, whichever
 * pane shows it. Mounted outside the editor `Activity`, so watchers keep
 * running while the chat fills the frame.
 */
export function TabWatchers() {
  // Tabs of other projects stay open in their slices, so their flags must outlive a switch.
  const projects = useLayoutStore((s) => s.projects)
  const activeProjectId = useLayoutStore((s) => s.activeProjectId)
  const everyKey = useMemo(
    () =>
      Object.entries(projects).flatMap(([id, p]) =>
        listPanes(p.history.present).flatMap((pane) =>
          pane.tabs.flatMap((t) => {
            const desc = descOf(t.ref, id)
            return desc ? [tabKey(desc)] : []
          }),
        ),
      ),
    [projects],
  )
  // Every field write rebuilds `projects`; reusing the previous descriptor per key keeps
  // each `Watch`'s `desc` stable, so its effects only re-run when the tab itself changes.
  const previous = useRef(new Map<string, TabDescriptor>())
  const open = useMemo(() => {
    const byKey = new Map<string, TabDescriptor>()
    const slice = activeProjectId ? projects[activeProjectId] : undefined
    if (slice && activeProjectId)
      for (const pane of listPanes(slice.history.present))
        for (const t of pane.tabs) {
          const desc = descOf(t.ref, activeProjectId)
          if (!desc) continue
          const key = tabKey(desc)
          if (!byKey.has(key)) byKey.set(key, previous.current.get(key) ?? desc)
        }
    previous.current = byKey
    return byKey
  }, [projects, activeProjectId])
  // retain is a no-op when no key went stale.
  useEffect(() => retain(everyKey), [everyKey])

  return (
    <>
      {[...open].map(([key, desc]) => {
        const Watch = kindOf(desc).Watch as React.ComponentType<{ desc: TabDescriptor }> | undefined
        return Watch ? (
          <WatchBoundary key={key}>
            <Suspense fallback={null}>
              <Watch desc={desc} />
            </Suspense>
          </WatchBoundary>
        ) : null
      })}
    </>
  )
}
