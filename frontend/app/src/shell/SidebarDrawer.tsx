/** The phone's sidebar, the rail and its view as a left drawer over the page. */
import { useEffect, useRef, type CSSProperties } from "react"
import { Separator } from "@/components/ui/separator"
import { Sheet, SheetContent } from "@/components/ui/sheet"
import { SHELL } from "@/lib/shell-dimensions"
import { useDialogStore } from "@/lib/stores/dialogs"
import { RailNav } from "./Rail"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"
import { ViewHost } from "./ViewHost"
import { VIEWS } from "./views"

const VIEW_PANEL_ID = "drawer-view"

export function SidebarDrawer() {
  const scope = usePageScope()
  const projectId = scope.kind === "project" ? scope.projectId : undefined
  const open = useShellStore((s) => s.drawerOpen)
  const last = useShellStore((s) => (projectId ? s.lastViews[projectId] : undefined))
  const paletteOpen = useShellStore((s) => s.paletteOpen)
  const dialogOpen = useDialogStore((s) => s.open !== null)
  const popup = useRef<HTMLDivElement>(null)
  const { openDrawer, closeDrawer } = useShellStore.getState()

  // The palette and dialogs take over the screen.
  useEffect(() => {
    if (paletteOpen || dialogOpen) useShellStore.getState().closeDrawer()
  }, [paletteOpen, dialogOpen])

  if (!projectId) return null
  const view = VIEWS.find((v) => v.id === (last ?? "chats"))!
  return (
    <Sheet open={open} onOpenChange={(next) => !next && closeDrawer()}>
      <SheetContent
        side="left"
        variant="card"
        showCloseButton={false}
        aria-label="Sidebar"
        className="flex-row"
        ref={popup}
        // On the drawer itself, as a focused icon's tooltip would take the first Escape.
        initialFocus={popup}
        // Focus goes back to the opener, unless the palette or a dialog has taken it.
        finalFocus={() => !useShellStore.getState().paletteOpen && !useDialogStore.getState().open}
      >
        <RailNav
          orientation="vertical"
          onPick={closeDrawer}
          views={{
            current: view.id,
            panelId: VIEW_PANEL_ID,
            onSelect: (id) => openDrawer(projectId, id),
          }}
        />
        <Separator orientation="vertical" />
        <div
          id={VIEW_PANEL_ID}
          className="flex min-h-0 w-(--view-width) min-w-0 flex-col"
          style={{ "--view-width": `${SHELL.view}px` } as CSSProperties}
        >
          <ViewHost projectId={projectId} view={view} onClose={closeDrawer} onPick={closeDrawer} />
        </div>
      </SheetContent>
    </Sheet>
  )
}
