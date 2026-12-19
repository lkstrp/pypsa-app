/** Below md the rail is hidden; this top-left menu carries the same entries. */
import { Link } from "react-router"
import { FolderOpen, Menu } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Wallet } from "lucide-react"
import { cn } from "@/lib/utils"
import { openSettings } from "@/lib/stores/dialogs"
import { AccountMenuItems } from "./AccountMenu"
import { useBalanceCue } from "./use-balance-cue"
import { useRailEntries, type RailEntry } from "./rail-entries"

function Entry({ entry }: { entry: RailEntry }) {
  const Icon = entry.icon
  return (
    <DropdownMenuItem
      aria-expanded={entry.expanded}
      aria-haspopup={entry.dialogOpen === undefined ? undefined : "dialog"}
      onClick={entry.onSelect}
    >
      <Icon className="size-4" />
      {entry.label}
    </DropdownMenuItem>
  )
}

export function MobileMenu() {
  const { project, app } = useRailEntries()
  const balance = useBalanceCue()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={<IconButton label="Menu" side="bottom" />}>
        <Menu className="size-4" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-56">
        <DropdownMenuItem render={<Link to="/projects" />}>
          <FolderOpen className="size-4" />
          All projects
        </DropdownMenuItem>
        {project.map((e) => (
          <Entry key={e.id} entry={e} />
        ))}
        <DropdownMenuSeparator />
        {app.map((e) => (
          <Entry key={e.id} entry={e} />
        ))}
        {balance && (
          <DropdownMenuItem onClick={() => openSettings("usage")}>
            <Wallet className={cn("size-4", balance.tone)} />
            {balance.label}
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <AccountMenuItems />
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
