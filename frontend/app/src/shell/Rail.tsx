/**
 * The rail: a full-height icon column on the shell's left edge. The logo on
 * top, the project group (Home, Library, Activity) while a project is open,
 * and Feedback, Settings, the balance cue and the avatar at the bottom.
 */
import { useEffect } from "react"
import { Link } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { readJson, writeJson } from "@/lib/storage"
import { useAuth } from "@/lib/stores/auth"
import { AccountMenu } from "./AccountMenu"
import { BalanceCue } from "./BalanceCue"
import { useRailEntries, type RailEntry } from "./rail-entries"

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
    <Button variant="ghost" size="icon" aria-label="PyPSA App" render={<Link to="/projects" />}>
      <img src="/favicon.svg" alt="" className="size-5 shrink-0" />
    </Button>
  )

  if (!version) return trigger

  return (
    <Tooltip>
      <TooltipTrigger render={trigger} />
      <TooltipContent side="right">{`App ${version.version} · PyPSA ${version.pypsa_version}`}</TooltipContent>
    </Tooltip>
  )
}

function RailButton({ entry }: { entry: RailEntry }) {
  const Icon = entry.icon
  return (
    <IconButton
      label={entry.label}
      side="right"
      variant={entry.expanded ? "secondary" : "ghost"}
      aria-expanded={entry.expanded}
      onClick={entry.onSelect}
    >
      <Icon className="size-4" />
    </IconButton>
  )
}

export function Rail() {
  const { project, app } = useRailEntries()
  return (
    <nav aria-label="Rail" className="flex w-12 shrink-0 flex-col items-center gap-1 py-2">
      <LogoLink />
      {project.map((e) => (
        <RailButton key={e.id} entry={e} />
      ))}
      <div className="mt-auto flex flex-col items-center gap-1">
        {app.map((e) => (
          <RailButton key={e.id} entry={e} />
        ))}
        <BalanceCue />
        <AccountMenu />
      </div>
    </nav>
  )
}
