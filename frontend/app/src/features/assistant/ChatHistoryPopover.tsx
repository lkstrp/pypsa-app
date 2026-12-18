/** The chat-history popover, hand-rolled because the Autocomplete's key handling would swallow a row's overflow menu and rename input. */
import { type KeyboardEvent, type ReactElement, useMemo, useState } from "react"
import { Check, Ellipsis, MessageSquare, Pencil, Plus, Search, Trash2 } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { IconButton } from "@/components/icon-button"
import { RenameInput } from "@/components/rename-input"
import { Card } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Item } from "@/components/ui/item"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Separator } from "@/components/ui/separator"
import { useUpdateAgentSession } from "@/lib/api/queries"
import { dayGroupLabel } from "@/lib/format"
import { cn } from "@/lib/utils"
import { showDialog } from "@/lib/stores/dialogs"

export interface ChatHistorySession {
  id: string
  name: string
  updated_at: string
}

const optionId = (id: string) => `chat-history-option-${id}`

export function ChatHistoryPopover({
  sessions,
  activeId,
  canEdit,
  trigger,
  onSelect,
  onNewChat,
}: {
  sessions: ChatHistorySession[]
  activeId: string | undefined
  canEdit: boolean
  trigger: ReactElement
  onSelect: (id: string) => void
  /** Starts the new-chat composer. Offered as the first row to editors. */
  onNewChat: () => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState("")
  // Only opening, a search edit or a new activeId drops the pick, a refetched list keeps it.
  const [pick, setPick] = useState<{
    activeId: string | undefined
    id: string | undefined
  }>()
  const highlightedId = pick && pick.activeId === activeId ? pick.id : undefined
  const setHighlightedId = (id: string | undefined) => setPick({ activeId, id })
  const onOpenChange = (next: boolean) => {
    setPick(undefined)
    setOpen(next)
  }

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return q ? sessions.filter((s) => s.name.toLowerCase().includes(q)) : sessions
  }, [sessions, query])

  const fallbackId = filtered.some((s) => s.id === activeId) ? activeId : filtered[0]?.id
  const highlightedRow =
    filtered.find((s) => s.id === highlightedId) ?? filtered.find((s) => s.id === fallbackId)
  const index = highlightedRow ? filtered.indexOf(highlightedRow) : -1

  const groups = useMemo(() => {
    const order: string[] = []
    const rowsByLabel = new Map<string, ChatHistorySession[]>()
    for (const s of filtered) {
      const label = dayGroupLabel(s.updated_at)
      if (!rowsByLabel.has(label)) {
        rowsByLabel.set(label, [])
        order.push(label)
      }
      rowsByLabel.get(label)?.push(s)
    }
    return order.map((label, index) => ({
      label,
      id: `chat-history-group-${index}`,
      rows: rowsByLabel.get(label) ?? [],
    }))
  }, [filtered])

  const select = (id: string) => {
    onSelect(id)
    setOpen(false)
  }

  const onSearchKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") {
      e.preventDefault()
      setHighlightedId(filtered[Math.min(index + 1, filtered.length - 1)]?.id)
    } else if (e.key === "ArrowUp") {
      e.preventDefault()
      setHighlightedId(filtered[Math.max(index - 1, 0)]?.id)
    } else if (e.key === "Enter") {
      e.preventDefault()
      if (highlightedRow) select(highlightedRow.id)
    }
  }

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger render={trigger} />
      <PopoverContent align="start" className="w-80 gap-0 bg-transparent p-0 shadow-none ring-0">
        <Card variant="pop" className="w-80 gap-0 py-0">
          <div className="relative p-2 pb-1.5">
            <Search
              className="pointer-events-none absolute top-1/2 left-4 size-4 -translate-y-1/2 opacity-50"
              aria-hidden="true"
            />
            <Input
              className="pl-8"
              autoFocus
              aria-label="Search chats"
              aria-activedescendant={highlightedRow ? optionId(highlightedRow.id) : undefined}
              value={query}
              onChange={(e) => {
                setPick(undefined)
                setQuery(e.target.value)
              }}
              onKeyDown={onSearchKeyDown}
              placeholder="Search chats"
            />
          </div>
          {canEdit && (
            <div className="px-1 pb-1">
              <Item
                variant="row"
                render={<button type="button" />}
                onClick={() => {
                  onNewChat()
                  setOpen(false)
                }}
                className="cursor-pointer"
              >
                <Plus className="size-4 shrink-0 text-muted-foreground" />
                New conversation
              </Item>
            </div>
          )}
          <ul role="listbox" aria-label="Chats" className="max-h-80 overflow-y-auto px-1">
            {sessions.length === 0 ? (
              <li className="px-2 py-4 text-center text-sm text-muted-foreground">No chats yet</li>
            ) : filtered.length === 0 ? (
              <li className="px-2 py-4 text-center text-sm text-muted-foreground">
                No chats match
              </li>
            ) : (
              groups.map((group) => (
                <li key={group.label} role="group" aria-labelledby={group.id}>
                  <div
                    id={group.id}
                    className="px-2 py-1 text-xs font-medium text-muted-foreground"
                  >
                    {group.label}
                  </div>
                  <ul>
                    {group.rows.map((row) => (
                      <HistoryRow
                        key={row.id}
                        session={row}
                        active={row.id === activeId}
                        highlighted={row.id === highlightedRow?.id}
                        canEdit={canEdit}
                        onSelect={() => select(row.id)}
                        onClosePopover={() => setOpen(false)}
                      />
                    ))}
                  </ul>
                </li>
              ))
            )}
          </ul>
          <Separator />
          <div className="px-3 py-2 text-xs text-muted-foreground">
            All chats ({sessions.length})
          </div>
        </Card>
      </PopoverContent>
    </Popover>
  )
}

function HistoryRow({
  session,
  active,
  highlighted,
  canEdit,
  onSelect,
  onClosePopover,
}: {
  session: ChatHistorySession
  active: boolean
  highlighted: boolean
  canEdit: boolean
  onSelect: () => void
  onClosePopover: () => void
}) {
  const [renaming, setRenaming] = useState(false)
  const update = useUpdateAgentSession(session.id)

  // Keep the Actions menu mounted during rename, or Base UI's focus-restore races autoFocus and a spurious blur cancels it.
  return (
    <Item
      variant="row"
      render={<li />}
      id={optionId(session.id)}
      role="option"
      aria-selected={active}
      aria-current={active ? "true" : undefined}
      data-highlighted={highlighted ? "" : undefined}
      onClick={renaming ? undefined : onSelect}
      className={cn(
        "group/row cursor-default flex-nowrap select-none data-highlighted:outline-2 data-highlighted:-outline-offset-2 data-highlighted:outline-ring",
      )}
    >
      {renaming ? (
        <div
          className="min-w-0 flex-1"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <RenameInput
            initial={session.name}
            label="Session name"
            onDone={(value) => {
              setRenaming(false)
              const name = value?.trim()
              if (name && name !== session.name) update.mutate({ name })
            }}
          />
        </div>
      ) : (
        <>
          <MessageSquare className="size-4 shrink-0 text-muted-foreground" />
          <span className="min-w-0 flex-1 truncate">{session.name}</span>
          {active && <Check className="ml-auto size-4 shrink-0" aria-label="Active" />}
        </>
      )}
      {canEdit && (
        <span
          className={cn(
            "flex shrink-0 opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100",
            renaming && "hidden",
          )}
        >
          <DropdownMenu>
            <DropdownMenuTrigger
              render={
                <IconButton
                  label={`Actions for ${session.name}`}
                  onClick={(e) => e.stopPropagation()}
                />
              }
            >
              <Ellipsis className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
              <DropdownMenuItem onClick={() => setRenaming(true)}>
                <Pencil className="size-4" />
                Rename
              </DropdownMenuItem>
              <DropdownMenuItem
                onClick={() => {
                  showDialog({
                    kind: "delete-session",
                    id: session.id,
                    label: session.name,
                  })
                  onClosePopover()
                }}
              >
                <Trash2 className="size-4" />
                Delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </span>
      )}
    </Item>
  )
}
