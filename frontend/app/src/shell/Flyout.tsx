/** The Library and Activity flyouts: a non-modal panel on the stage's left edge, the stage stays live beside it. */
import { useEffect } from "react"
import { monitorForElements } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import { SquareSplitHorizontal } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { cn } from "@/lib/utils"
import { ActivityPanel } from "@/features/activity"
import { LibraryPanel } from "@/features/library"
import {
  ENTRY_DRAG,
  activeSlice,
  beginPicking,
  openTab,
  stageDropOp,
  useLayoutStore,
  type TabDescriptor,
} from "@/workspace"
import type { Layout } from "@/workspace/layout/model"
import { useShellStore } from "./store"

const TITLES = { library: "Library", activity: "Activity" } as const

export function Flyout({ projectId }: { projectId: string | undefined }) {
  const flyout = useShellStore((s) => s.flyout)
  const collapsed = useShellStore((s) => s.flyoutCollapsed)
  const setFlyout = useShellStore((s) => s.setFlyout)
  const setCollapsed = useShellStore((s) => s.setFlyoutCollapsed)
  const shown = flyout !== null && projectId !== undefined

  // Flyouts hold only the current project's things, so a project change or a global page closes them.
  useEffect(() => {
    if (flyout !== null && projectId === undefined) setFlyout(null)
  }, [flyout, projectId, setFlyout])
  useEffect(() => () => useShellStore.getState().setFlyout(null), [projectId])

  // While open, the default target pane is lit.
  useEffect(() => (shown ? beginPicking() : undefined), [shown])

  useEffect(() => {
    if (!shown) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented) setFlyout(null)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [shown, setFlyout])

  // A drop closes the flyout only if it opens something, judged on the drag-start layout because the stage's monitor may have applied it already.
  useEffect(() => {
    if (!shown) return
    let before: Layout | undefined
    return monitorForElements({
      canMonitor: ({ source }) => source.data.type === ENTRY_DRAG,
      onDragStart: () => {
        before = activeSlice(useLayoutStore.getState())?.history.present
        setCollapsed(true)
      },
      onDrop: (event) => {
        if (stageDropOp(event, before)) setFlyout(null)
        else setCollapsed(false)
      },
    })
  }, [shown, setFlyout, setCollapsed])

  if (!shown || !projectId) return null

  const open = (desc: TabDescriptor) => openTab(desc)
  const openAsTab = () => {
    openTab({ kind: flyout, projectId })
    setFlyout(null)
  }

  return (
    <Card
      variant="pop"
      render={<aside />}
      aria-label={`${TITLES[flyout]} flyout`}
      data-collapsed={collapsed}
      className={cn(
        "absolute top-0 left-1.5 z-overlay h-4/5 max-h-full gap-0 py-0",
        collapsed ? "w-3 overflow-hidden" : "w-82.5 max-w-full",
      )}
    >
      <div className={cn("flex min-h-0 flex-1 flex-col", collapsed && "invisible")}>
        <div className="flex shrink-0 items-center justify-between gap-2 px-2.5 pt-2.5 pb-0.5">
          <span className="text-panel font-semibold">{TITLES[flyout]}</span>
          <Button variant="muted" size="xs" onClick={openAsTab} className="-my-1">
            Open as a surface
            <SquareSplitHorizontal className="size-3.5" />
          </Button>
        </div>
        <div className="min-h-0 flex-1">
          {flyout === "library" ? (
            <LibraryPanel projectId={projectId} onOpen={open} />
          ) : (
            <ActivityPanel projectId={projectId} onOpen={open} />
          )}
        </div>
      </div>
    </Card>
  )
}
