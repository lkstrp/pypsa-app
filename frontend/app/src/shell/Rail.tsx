/** The desktop rail, a slim card of icons on the left edge. */
import { FolderKanban, Search, Settings } from "lucide-react"
import { Link, useLocation } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { ShellCard } from "@/components/ui/shell-card"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { openSettings } from "@/lib/stores/dialogs"
import { AccountMenu } from "./AccountMenu"
import { useAppVersion } from "./app-version"
import { ProjectSwitcher } from "./ProjectSwitcher"
import { usePageScope } from "./scope"
import { useShellStore } from "./store"

export function Rail() {
  const scope = usePageScope()
  const { pathname } = useLocation()
  const version = useAppVersion()
  const paletteOpen = useShellStore((s) => s.paletteOpen)
  const setPaletteOpen = useShellStore((s) => s.setPaletteOpen)
  const paletteKey = useShortcutLabel("palette.open")
  const current = (to: string) => (pathname === to ? "page" : undefined)

  return (
    <ShellCard className="w-13 shrink-0 print:hidden">
      <nav aria-label="Rail" className="flex min-h-0 flex-1 flex-col items-center gap-1 py-2">
        <Tooltip>
          <TooltipTrigger
            render={
              <Button
                variant="rail"
                aria-label="Start"
                aria-current={current("/projects/new")}
                render={<Link to="/projects/new" />}
              />
            }
          >
            <img src="/favicon.svg" alt="" className="size-5.5 shrink-0" />
          </TooltipTrigger>
          <TooltipContent side="right">
            <div>
              Start
              {/* Toned from the inverted tooltip's text, as the page's muted ink would not read on it. */}
              {version?.map((line) => (
                <div key={line} className="text-background/75">
                  {line}
                </div>
              ))}
            </div>
          </TooltipContent>
        </Tooltip>
        {scope.kind === "project" ? (
          <ProjectSwitcher projectId={scope.projectId} placement="rail" />
        ) : (
          <IconButton
            label="Projects"
            side="right"
            variant="rail"
            size="default"
            aria-current={current("/projects")}
            render={<Link to="/projects" />}
          >
            <FolderKanban />
          </IconButton>
        )}
        <IconButton
          label="Search and commands"
          shortcut={paletteKey}
          side="right"
          variant="rail"
          size="default"
          aria-haspopup="dialog"
          aria-expanded={paletteOpen}
          onClick={() => setPaletteOpen(!paletteOpen)}
        >
          <Search />
        </IconButton>
        <div className="flex-1" />
        <IconButton
          label="Settings"
          side="right"
          variant="rail"
          size="default"
          onClick={() => openSettings()}
        >
          <Settings />
        </IconButton>
        <AccountMenu placement="rail" />
      </nav>
    </ShellCard>
  )
}
