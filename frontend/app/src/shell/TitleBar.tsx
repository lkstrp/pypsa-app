/**
 * The top bar: logo and switcher, the command bar slot, undo/redo once the stage has history, and the account menu.
 */
import { useEffect, type ReactNode } from "react"
import { Redo2, Undo2 } from "lucide-react"
import { Link } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { readJson, writeJson } from "@/lib/storage"
import { useAuth } from "@/lib/stores/auth"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { ChatToggle, canRedo, canUndo, useLayoutStore } from "@/workspace"
import { redoLayout, undoLayout } from "@/workspace/stage/close"
import { AccountMenu } from "./AccountMenu"
import { OnStage } from "./OnStage"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { usePageScope } from "./scope"

/** The last /version payload, so the badge paints before the fetch resolves. */
const VERSION_CACHE_KEY = "pypsa-version-cache"

interface CachedVersion {
  version: string
  pypsa_version: string
}

const isCachedVersion = (v: unknown): v is CachedVersion =>
  !!v &&
  typeof v === "object" &&
  typeof (v as Partial<CachedVersion>).version === "string" &&
  typeof (v as Partial<CachedVersion>).pypsa_version === "string"

const readCachedVersion = (): CachedVersion | null => readJson(VERSION_CACHE_KEY, isCachedVersion)

/** The brand mark linking to all projects, showing the app and PyPSA versions on hover. */
function LogoLink() {
  const { version: freshVersion } = useAuth()
  const version = freshVersion ?? readCachedVersion()

  useEffect(() => {
    if (!freshVersion) return
    const { version: v, pypsa_version } = freshVersion
    writeJson(VERSION_CACHE_KEY, { version: v, pypsa_version })
  }, [freshVersion])

  const trigger = (
    <Button variant="dock" aria-label="PyPSA - all projects" render={<Link to="/projects" />}>
      <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
    </Button>
  )

  if (!version) return trigger

  return (
    <Tooltip>
      <TooltipTrigger render={trigger} />
      <TooltipContent side="bottom">{`App ${version.version} · PyPSA ${version.pypsa_version}`}</TooltipContent>
    </Tooltip>
  )
}

function UndoRedo() {
  const undoable = useLayoutStore(canUndo)
  const redoable = useLayoutStore(canRedo)
  const undoKey = useShortcutLabel("layout.undo")
  const redoKey = useShortcutLabel("layout.redo")
  // Hidden while there is nothing to step through; once either can act, both show so the arrows never move.
  if (!undoable && !redoable) return null
  return (
    <>
      <IconButton
        label="Undo"
        shortcut={undoKey}
        side="bottom"
        variant="bar"
        disabled={!undoable}
        onClick={undoLayout}
      >
        <Undo2 className="size-4" />
      </IconButton>
      <IconButton
        label="Redo"
        shortcut={redoKey}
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
    <div data-slot="title-bar" className="flex h-11 shrink-0 items-center gap-2 px-3 print:hidden">
      {/* Equal side columns keep the command bar on the title bar's centre axis, whatever the sides hold. */}
      <div className="flex min-w-0 flex-1 basis-0 items-center gap-2">
        <LogoLink />
        {/* A global page's card header names it, so the bar holds no title there. */}
        {scope.kind === "project" && <ProjectSwitcher projectId={scope.projectId} />}
      </div>
      <div data-slot="command-bar" className="flex min-w-0 justify-center">
        {commandBar}
      </div>
      <div className="flex min-w-0 flex-1 basis-0 items-center justify-end gap-0.5 md:gap-3">
        {project && (
          <>
            <UndoRedo />
            {isMobile && (
              <>
                <OnStage />
                <ChatToggle />
              </>
            )}
          </>
        )}
        <AccountMenu />
      </div>
    </div>
  )
}
