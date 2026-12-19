/**
 * The dock on the shell's left edge: logo, project group while a project is open, then Feedback, Settings, balance cue and avatar.
 */
import { useEffect } from "react"
import { Link } from "react-router"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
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
    <Button
      variant="dock"
      aria-label="PyPSA - all projects"
      className="mb-2"
      render={<Link to="/projects" />}
    >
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
      variant="dock"
      size="default"
      aria-expanded={entry.expanded}
      aria-haspopup={entry.dialogOpen === undefined ? undefined : "dialog"}
      data-active={entry.expanded || entry.dialogOpen || undefined}
      aria-current={entry.current ? "page" : undefined}
      onClick={entry.onSelect}
    >
      <Icon className="size-4" />
    </IconButton>
  )
}

export function Rail() {
  const { project, app } = useRailEntries()
  return (
    <Card
      variant="surface"
      render={<nav aria-label="Rail" />}
      className="fixed inset-y-1.5 left-1.5 z-raised w-9 items-center gap-0.5 p-1 print:hidden"
    >
      <LogoLink />
      {project.map((e) => (
        <RailButton key={e.id} entry={e} />
      ))}
      <div className="mt-auto flex flex-col items-center gap-0.5">
        {app.map((e) => (
          <RailButton key={e.id} entry={e} />
        ))}
        <BalanceCue />
        <AccountMenu />
      </div>
    </Card>
  )
}
