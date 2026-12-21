import { useQueryClient } from "@tanstack/react-query"
import { useEffect, useMemo, useState } from "react"
import { useLocation, useNavigate } from "react-router"
import {
  Command,
  CommandDialog,
  CommandFooter,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
} from "@/components/ui/command"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { QueryBoundary } from "@/components/QueryBoundary"
import { Kbd } from "@/components/ui/kbd"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { Search } from "lucide-react"
import { LIBRARY_KINDS } from "@/features/library"
import { useActiveSessions } from "@/features/assistant"
import { useAuth } from "@/lib/stores/auth"
import { useShellStore } from "./store"
import { routeHasComposer } from "./composer"
import { useProjectContents, useProjects } from "@/lib/api/queries"
import { isMac } from "@/lib/keys"
import { useShortcut } from "@/lib/shortcuts/dispatch"
import { ShortcutKbd } from "@/lib/shortcuts/ShortcutKbd"
import { canEdit } from "@/lib/roles"
import {
  beginPicking,
  kindOf,
  openTab,
  useFocusedDescriptor,
  useLayoutStore,
  useProjectId,
  useRenameStore,
} from "@/workspace"
import { SurfaceName } from "@/workspace/stage/Pill"
import {
  ON_STAGE,
  entityCommands,
  groupedCommands,
  projectCommands,
  sessionCommands,
  stageCommands,
  tabCommands,
  compareCommands,
  type Command as CommandDef,
  type CommandCtx,
} from "./commands"
import { searchCommandGroups } from "./search"

/** `palette` is the desktop popover form. */
function PaletteBody({ onDone, palette }: { onDone: () => void; palette?: boolean }) {
  const selectSession = useActiveSessions((s) => s.setActiveSession)
  const focused = useFocusedDescriptor()
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const { runsEnabled, canAdminister, localFiles } = useAuth()
  // Same params as the library and the project facet, so this shares their cache entry.
  const { data: projects } = useProjects()
  const activeProjectId = useProjectId()
  const inWorkspace = activeProjectId !== undefined
  const hasComposer = routeHasComposer(useLocation().pathname)
  const isMobile = useIsMobile()
  const activeProjectRole = projects?.data?.find((p) => p.id === activeProjectId)?.effective_role
  // Same params as the library, so this shares its cache entry rather than adding one.
  const { data: contents } = useProjectContents(activeProjectId || undefined)
  // A fixed loop over a static table, so the hooks run in the same order every render.
  // The kinds share the library's queries, and a kind that is off lists nothing.
  const lists = LIBRARY_KINDS.map((kind) => kind.explorer!.useList(activeProjectId || undefined))
  // Editor predicates read live layout-store state, so it is a memo input.
  const layoutState = useLayoutStore()
  const groupId = useShellStore((s) => s.paletteTarget) ?? undefined
  const [query, setQuery] = useState("")

  const canEditActiveProject = activeProjectRole !== undefined && canEdit(activeProjectRole)
  const ctx: CommandCtx = useMemo(
    () => ({
      groupId,
      runsEnabled,
      canAdminister,
      inWorkspace,
      hasComposer,
      isMobile,
      localFiles,
      canEditActiveProject,
      navigate,
      selectSession,
      queryClient,
    }),
    [
      groupId,
      runsEnabled,
      canAdminister,
      inWorkspace,
      hasComposer,
      isMobile,
      localFiles,
      canEditActiveProject,
      navigate,
      selectSession,
      queryClient,
    ],
  )

  const kindItems = lists.map((l) => (l.unavailable ? undefined : l.items))
  // The focused tab's own row, when its kind's list is loaded.
  const focusedItem = (() => {
    if (!focused || !activeProjectId) return undefined
    const i = LIBRARY_KINDS.findIndex((k) => k.id === focused.kind)
    if (i < 0) return undefined
    const kind = kindOf(focused)
    return kindItems[i]?.find(
      (item) => kind.key(kind.explorer!.rowOf(item, activeProjectId).desc) === kind.key(focused),
    )
  })()
  const all = useMemo(
    () =>
      groupedCommands(
        ctx,
        activeProjectId
          ? [
              ...stageCommands(),
              ...tabCommands(focused ?? null, {
                projectId: activeProjectId,
                canEdit: canEditActiveProject,
                open: (desc) => openTab(desc, { groupId }),
                startRename: useRenameStore.getState().startRename,
                queryClient,
                item: focusedItem,
              }),
              ...compareCommands(),
              ...LIBRARY_KINDS.flatMap((kind, i) =>
                kindItems[i] ? entityCommands(kind, kindItems[i], activeProjectId) : [],
              ),
              ...sessionCommands(contents?.sessions ?? [], activeProjectId),
            ]
          : projectCommands(projects?.data ?? []),
      ),
    // `kindItems` is rebuilt each render; its contents change only with the queries.
    // oxfmt-ignore
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [ctx, ...kindItems, focused, focusedItem, contents?.sessions, projects, activeProjectId, layoutState],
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
    <Command
      items={groups}
      value={query}
      onValueChange={setQuery}
      variant={palette ? "palette" : undefined}
    >
      <div onKeyDownCapture={onKeyDownCapture}>
        <CommandInput placeholder="Search commands…" hint={palette ? <Kbd>esc</Kbd> : undefined} />
        <CommandList>
          <CommandEmpty>No results found.</CommandEmpty>
          {groups.map((group) => (
            <CommandGroup key={group.value} heading={group.value} items={group.items}>
              {group.items.map((cmd) => (
                <CommandItem key={cmd.id} value={cmd} onClick={(e) => run(cmd, e.altKey)}>
                  {cmd.icon && <cmd.icon />}
                  {cmd.surface ? <SurfaceName surface={cmd.surface} /> : <span>{cmd.label}</span>}
                  {cmd.shortcutId && <ShortcutKbd id={cmd.shortcutId} className="ml-auto" />}
                </CommandItem>
              ))}
            </CommandGroup>
          ))}
        </CommandList>
        {palette && groups.length > 0 && (
          <CommandFooter>
            <span>
              <Kbd>↵</Kbd> open
            </span>
            <span>
              <Kbd>{isMac ? "⌘↵" : "Ctrl+↵"}</Kbd> open in new group
            </span>
          </CommandFooter>
        )}
      </div>
    </Command>
  )
}

/** A point at the top centre of the stage, or the viewport centre before it mounts. */
const stageTop = {
  getBoundingClientRect: () => {
    const stage = document.getElementById("editor-area")?.getBoundingClientRect()
    return new DOMRect(stage ? stage.left + stage.width / 2 : window.innerWidth / 2, 6, 0, 0)
  },
}

const ALL_CONTEXTS = ["outside", "composer", "field"] as const

/** The title-bar field and its list, a popover under the field and a dialog below `md`. */
export function CommandPalette() {
  const open = useShellStore((s) => s.paletteOpen)
  const setOpen = useShellStore((s) => s.setPaletteOpen)
  const isMobile = useIsMobile()

  // Open, the palette's own input is a text field, so it must still close the palette from there.
  useShortcut(
    "palette.open",
    () => setOpen(!useShellStore.getState().paletteOpen),
    true,
    open ? ALL_CONTEXTS : undefined,
  )

  useEffect(() => (open ? beginPicking() : undefined), [open])

  const body = (palette: boolean) => (
    <QueryBoundary>
      <PaletteBody onDone={() => setOpen(false)} palette={palette} />
    </QueryBoundary>
  )

  const trigger = (
    <Button variant="command" aria-label="Type a command or search…">
      <Search className="size-4 shrink-0" />
      <span className="min-w-0 truncate">Type a command or search…</span>
      <ShortcutKbd id="palette.open" />
    </Button>
  )

  if (isMobile) {
    // The bar would truncate to a stub on a phone's title bar, so it is a button there.
    return (
      <>
        <IconButton label="Type a command or search…" side="bottom" onClick={() => setOpen(!open)}>
          <Search className="size-4" />
        </IconButton>
        <CommandDialog open={open} onOpenChange={setOpen}>
          {body(false)}
        </CommandDialog>
      </>
    )
  }
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger render={trigger} />
      <PopoverContent
        variant="pop"
        anchor={stageTop}
        side="bottom"
        align="center"
        sideOffset={0}
        className="w-130 max-w-full"
      >
        {body(true)}
      </PopoverContent>
    </Popover>
  )
}
