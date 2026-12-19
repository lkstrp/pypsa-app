/**
 * The title bar above the stage. On a project page: the project switcher, the
 * command bar slot, undo, redo and On stage. On a global page: the page's
 * title and the slot. Below `md` it also carries the rail's menu button and
 * the chat toggle, since there is no rail and the tab strip's toggle is gone.
 */
import type { ReactNode } from "react"
import { Redo2, Undo2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { KEYS } from "@/lib/keys"
import { ChatToggle, canRedo, canUndo, useLayoutStore } from "@/workspace"
import { redoLayout, undoLayout } from "@/workspace/stage/close"
import { MobileMenu } from "./MobileMenu"
import { OnStage } from "./OnStage"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { usePageScope } from "./scope"

function UndoRedo() {
  const undoable = useLayoutStore(canUndo)
  const redoable = useLayoutStore(canRedo)
  return (
    <>
      <IconButton
        label="Undo"
        shortcut={KEYS.undo}
        side="bottom"
        variant="bar"
        disabled={!undoable}
        onClick={undoLayout}
      >
        <Undo2 className="size-4" />
      </IconButton>
      <IconButton
        label="Redo"
        shortcut={KEYS.redo}
        side="bottom"
        variant="bar"
        disabled={!redoable}
        onClick={redoLayout}
      >
        <Redo2 className="size-4" />
      </IconButton>
    </>
  )
}

/** `commandBar` fills the slot between the title and the stage controls. */
export function TitleBar({ commandBar }: { commandBar?: ReactNode }) {
  const scope = usePageScope()
  const isMobile = useIsMobile()
  const project = scope.kind === "project"

  return (
    <div data-slot="title-bar" className="flex h-10 shrink-0 items-center gap-2 px-2 print:hidden">
      {/* Equal side columns keep the command bar on the title bar's centre axis, whatever the sides hold. */}
      <div className="flex min-w-0 flex-1 basis-0 items-center gap-2">
        {isMobile && <MobileMenu />}
        {scope.kind === "project" ? (
          <ProjectSwitcher projectId={scope.projectId} />
        ) : (
          <h1 className="min-w-0 truncate px-1.5 text-sm font-semibold">{scope.title}</h1>
        )}
      </div>
      <div data-slot="command-bar" className="flex min-w-0 justify-center">
        {commandBar}
      </div>
      <div className="flex min-w-0 flex-1 basis-0 items-center justify-end gap-0.5 md:gap-3">
        {project && (
          <>
            <UndoRedo />
            <OnStage />
            {isMobile && <ChatToggle />}
          </>
        )}
      </div>
    </div>
  )
}
