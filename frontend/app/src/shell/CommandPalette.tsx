import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useMemo, useState } from "react"
import { useNavigate } from "react-router"
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { IconButton } from "@/components/icon-button"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Kbd } from "@/components/ui/kbd"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { Search } from "lucide-react"
import { LIBRARY_KINDS } from "@/features/library"
import { useActiveSessions } from "@/features/assistant"
import { useAuth } from "@/lib/stores/auth"
import { useShellStore } from "./store"
import { useProjectContents, useProjects } from "@/lib/api/queries"
import { KEYS, isMac, isTypingTarget } from "@/lib/keys"
import { canEdit } from "@/lib/roles"
import { beginPicking, useFocusedDescriptor, useLayoutStore, useProjectId } from "@/workspace"
import { SurfaceName } from "@/workspace/stage/Pill"
import {
  ON_STAGE,
  entityCommands,
  groupedCommands,
  projectCommands,
  sessionCommands,
  stageCommands,
  type Command as CommandDef,
  type CommandCtx,
} from "./commands"
import { searchCommandGroups } from "./search"

function PaletteBody({ onDone }: { onDone: () => void }) {
  const selectSession = useActiveSessions((s) => s.setActiveSession)
  const focused = useFocusedDescriptor()
  const networkPath = focused?.kind === "network" ? focused.path : undefined
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { runsEnabled, canAdminister, localFiles } = useAuth()
  // Same params as the library and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()
  const activeProjectId = useProjectId()
  const inWorkspace = activeProjectId !== undefined
  const activeProjectRole = projects?.data?.find((p) => p.id === activeProjectId)?.effective_role
  // Same params as the library, so this shares its cache entry rather than adding one.
  const { data: contents } = useProjectContents(activeProjectId || undefined)
  // A fixed loop over a static table, so the hooks run in the same order every render.
  // The kinds share the library's queries, and a kind that is off lists nothing.
  const lists = LIBRARY_KINDS.map((kind) => kind.explorer!.useList(activeProjectId || undefined))
  // Editor predicates read live layout-store state, so it is a memo input.
  const layoutState = useLayoutStore()
  const paneId = useShellStore((s) => s.paletteTarget) ?? undefined
  const [query, setQuery] = useState("")

  const canEditActiveProject = activeProjectRole !== undefined && canEdit(activeProjectRole)
  const ctx: CommandCtx = useMemo(
    () => ({
      paneId,
      networkPath,
      runsEnabled,
      canAdminister,
      inWorkspace,
      localFiles,
      canEditActiveProject,
      navigate,
      selectSession,
      queryClient,
    }),
    [
      paneId,
      networkPath,
      runsEnabled,
      canAdminister,
      inWorkspace,
      localFiles,
      canEditActiveProject,
      navigate,
      selectSession,
      queryClient,
    ],
  )

  const kindItems = lists.map((l) => (l.unavailable ? undefined : l.items))
  const all = useMemo(
    () =>
      groupedCommands(
        ctx,
        activeProjectId
          ? [
              ...stageCommands(),
              ...LIBRARY_KINDS.flatMap((kind, i) =>
                kindItems[i] ? entityCommands(kind, kindItems[i], activeProjectId) : [],
              ),
              ...sessionCommands(contents?.sessions ?? [], activeProjectId),
            ]
          : projectCommands(projects?.data ?? []),
      ),
    // `kindItems` is rebuilt each render; its contents change only with the queries.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [ctx, ...kindItems, contents?.sessions, projects, activeProjectId, layoutState],
  )
  // On stage lists the open surfaces up front, once typing starts the Open groups find them.
  const groups = query
    ? searchCommandGroups(
        all.filter(([name]) => name !== ON_STAGE),
        query,
      )
    : searchCommandGroups(all, query)

  const run = (cmd: CommandDef, beside: boolean) => {
    onDone()
    cmd.run({ ...ctx, beside })
  }
  // Mod+Enter runs the highlighted command beside the target.
  const onKeyDownCapture = (e: React.KeyboardEvent) => {
    if (e.key !== "Enter" || !(isMac ? e.metaKey : e.ctrlKey)) return
    e.preventDefault()
    e.stopPropagation()
    e.currentTarget
      .querySelector<HTMLElement>("[data-slot=command-item][data-highlighted]")
      ?.dispatchEvent(new MouseEvent("click", { bubbles: true, altKey: true }))
  }

  return (
    <Command items={groups} value={query} onValueChange={setQuery}>
      <div onKeyDownCapture={onKeyDownCapture}>
        <CommandInput placeholder="Search commands…" />
        <CommandList>
          <CommandEmpty>No results found.</CommandEmpty>
          {groups.map((group) => (
            <CommandGroup key={group.value} heading={group.value} items={group.items}>
              {group.items.map((cmd) => (
                <CommandItem key={cmd.id} value={cmd} onClick={(e) => run(cmd, e.altKey)}>
                  {cmd.icon && <cmd.icon />}
                  {cmd.surface ? <SurfaceName surface={cmd.surface} /> : <span>{cmd.label}</span>}
                  {cmd.shortcut && <Kbd className="ml-auto">{cmd.shortcut}</Kbd>}
                </CommandItem>
              ))}
            </CommandGroup>
          ))}
        </CommandList>
      </div>
    </Command>
  )
}

/** The title-bar field and its list, a popover under the field and a dialog below `md`. */
export function CommandPalette() {
  const open = useShellStore((s) => s.paletteOpen)
  const setOpen = useShellStore((s) => s.setPaletteOpen)
  const isMobile = useIsMobile()

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key.toLowerCase() !== "k" || !(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey)
        return
      const s = useShellStore.getState()
      if (!s.paletteOpen && isTypingTarget(e.target)) return
      e.preventDefault()
      s.setPaletteOpen(!s.paletteOpen)
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [])

  // While the list is open the default target pane is lit.
  useEffect(() => (open ? beginPicking() : undefined), [open])

  const body = (
    <QueryBoundary>
      <PaletteBody onDone={() => setOpen(false)} />
    </QueryBoundary>
  )

  const trigger = (
    <button
      type="button"
      className="flex h-8 w-full max-w-md min-w-0 items-center gap-2 rounded-lg border border-input/30 bg-input/30 px-2 text-sm text-muted-foreground hover:bg-input/50"
    >
      <Search className="size-4 shrink-0 opacity-50" />
      <span className="min-w-0 flex-1 truncate text-left">Type a command or search…</span>
      <Kbd className="max-md:hidden">{KEYS.palette}</Kbd>
    </button>
  )

  if (isMobile) {
    // The bar would truncate to a stub on a phone's title bar, so it is a button there.
    return (
      <>
        <IconButton label="Type a command or search…" side="bottom" onClick={() => setOpen(!open)}>
          <Search className="size-4" />
        </IconButton>
        <CommandDialog open={open} onOpenChange={setOpen}>
          {body}
        </CommandDialog>
      </>
    )
  }
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={trigger} />
      <PopoverContent align="center" className="w-lg max-w-full gap-0 p-0">
        {body}
      </PopoverContent>
    </Popover>
  )
}
