import { KeyRound, MoreHorizontal, Server } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { ListTable, type ListColumn } from "@/components/list-controls"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import type { BackendResponse } from "@/lib/api/types"
import { useAdminBackends } from "@/lib/api/queries"
import { showDialog } from "@/lib/stores/dialogs"
import { NoPriceBadge } from "../NoPriceBadge"

const BACKEND_COLUMNS: ListColumn<BackendResponse>[] = [
  {
    value: "active",
    label: "Active",
    cell: (b) =>
      b.is_active ? (
        <Badge variant="success">Active</Badge>
      ) : (
        <Badge variant="muted">Inactive</Badge>
      ),
  },
  {
    value: "created",
    label: "Created",
    className: "hidden md:table-cell",
    numeric: true,
    cellClassName: "text-muted-foreground",
    cell: (b) => <DateTime value={b.created_at} variant="day" />,
  },
  {
    value: "access",
    label: "Access",
    className: "hidden md:table-cell",
    cellClassName: "text-muted-foreground",
    cell: (b) => {
      if (b.open_to_members) return "All members"
      const n = b.allowlist_users.length
      if (n === 0) return "Admins only"
      return n === 1 ? "1 user" : `${n} users`
    },
  },
]

export function BackendsTab() {
  const { data: backends, isPending } = useAdminBackends()

  return (
    <ListTable
      columns={BACKEND_COLUMNS}
      rows={backends}
      isLoading={isPending}
      primaryHeader="Name"
      rowKey={(b) => b.id}
      renderPrimaryCell={(b) => (
        <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-mono font-medium">{b.name}</span>
          <NoPriceBadge priced={b.priced} />
        </span>
      )}
      rowMenu={(b) => (
        <div className="flex justify-end">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<IconButton label="Backend actions" size="icon" className="size-7" />}
            >
              <MoreHorizontal className="size-4" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem
                onClick={() => showDialog({ kind: "backend-allowlist", id: b.id, label: b.name })}
              >
                <KeyRound className="size-4" />
                Edit access
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      )}
      empty={
        <Empty className="border-0 py-20">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <Server />
            </EmptyMedia>
            <EmptyTitle>No backends configured</EmptyTitle>
            <EmptyDescription>Add one in the server configuration.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      }
    />
  )
}
