/**
 * The top bar below `md`.
 */
import { Link } from "react-router"
import { Search } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { ChatToggle, UndoRedo } from "@/workspace"
import { AccountMenu } from "./AccountMenu"
import { useAppVersion } from "./app-version"
import { OnStage } from "./OnStage"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"

/** The brand mark linking to all projects, showing the app and PyPSA versions on hover. */
function LogoLink() {
  const version = useAppVersion()

  const trigger = (
    <Button variant="dock" aria-label="PyPSA - all projects" render={<Link to="/projects" />}>
      <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
    </Button>
  )

  if (!version) return trigger

  return (
    <Tooltip>
      <TooltipTrigger render={trigger} />
      <TooltipContent side="bottom">{version.join(" · ")}</TooltipContent>
    </Tooltip>
  )
}

export function TitleBar() {
  const scope = usePageScope()
  const paletteOpen = useShellStore((s) => s.paletteOpen)
  const setPaletteOpen = useShellStore((s) => s.setPaletteOpen)

  return (
    <div data-slot="title-bar" className="flex h-11 shrink-0 items-center gap-2 px-3 print:hidden">
      {/* Equal side columns keep the palette button on the title bar's centre axis, whatever the sides hold. */}
      <div className="flex min-w-0 flex-1 basis-0 items-center gap-2">
        <LogoLink />
        {/* A global page's card header names it, so the bar holds no title there. */}
        {scope.kind === "project" && <ProjectSwitcher projectId={scope.projectId} />}
      </div>
      <div data-slot="command-bar" className="flex min-w-0 justify-center">
        <IconButton
          label="Type a command or search…"
          side="bottom"
          aria-haspopup="dialog"
          aria-expanded={paletteOpen}
          onClick={() => setPaletteOpen(!paletteOpen)}
        >
          <Search className="size-4" />
        </IconButton>
      </div>
      <div className="flex min-w-0 flex-1 basis-0 items-center justify-end gap-0.5">
        {scope.kind === "project" && (
          <>
            <UndoRedo size="icon-sm" variant="bar" side="bottom" />
            <OnStage />
            <ChatToggle />
          </>
        )}
        <AccountMenu />
      </div>
    </div>
  )
}
