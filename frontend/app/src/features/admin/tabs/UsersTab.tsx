import {
  Ban,
  Check,
  KeyRound,
  MoreHorizontal,
  Plus,
  RotateCcw,
  ShieldCheck,
  Trash2,
  User as UserIcon,
  Users,
  Wallet,
  X,
} from "lucide-react"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import { AdminAction } from "../action-slot"
import { Badge } from "@/components/ui/badge"
import type { BadgeVariant } from "@/components/ui/badge-variants"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { ListPage } from "@/components/list-page"
import type { ListColumn } from "@/components/list-controls"
import { IconButton } from "@/components/icon-button"
import { DateTime } from "@/components/date-time"
import { humanize } from "@/lib/format"
import { BALANCE_TONE_CLASS, balanceTone } from "@/features/usage"
import { cn } from "@/lib/utils"
import { useAuth, useMoney } from "@/lib/stores/auth"
import { showDialog } from "@/lib/stores/dialogs"
import type { UserResponse } from "@/lib/api/types"
import {
  type UserStatus,
  adminUsersQuery,
  useApproveUser,
  useDisableUser,
  useEnableUser,
  useSetUserRole,
} from "@/lib/api/queries"

/** Badge tint per lifecycle state, so pending/disabled read as distinct from active at a glance. */
const STATUS_VARIANT: Record<UserStatus, BadgeVariant> = {
  pending: "secondary",
  active: "success",
  disabled: "destructive",
}

const BALANCE_COLUMN: ListColumn<UserResponse> = {
  value: "balance",
  label: "Balance",
  numeric: true,
  cell: (u) =>
    u.no_limit ? (
      <span className="text-muted-foreground">No limit</span>
    ) : (
      <UserBalance balance={u.balance ?? null} />
    ),
}

function UserBalance({ balance }: { balance: number | null }) {
  const money = useMoney()
  if (balance === null) return <span className="text-muted-foreground">–</span>
  return (
    <span className={cn("tabular-nums", BALANCE_TONE_CLASS[balanceTone(balance, null)])}>
      {money(balance)}
    </span>
  )
}

const USER_COLUMNS: ListColumn<UserResponse>[] = [
  {
    value: "email",
    label: "Email",
    className: "hidden md:table-cell",
    cellClassName: "text-muted-foreground",
    sortField: "email",
    cell: (u) => u.email ?? "–",
  },
  {
    value: "role",
    label: "Role",
    sortField: "role",
    cell: (u) => <Badge variant="outline">{humanize(u.role)}</Badge>,
  },
  {
    value: "status",
    label: "Status",
    cell: (u) => {
      const status = u.status as UserStatus
      return <Badge variant={STATUS_VARIANT[status]}>{humanize(status)}</Badge>
    },
  },
  {
    value: "last_login",
    label: "Last login",
    className: "hidden md:table-cell",
    cellClassName: "text-muted-foreground",
    sortField: "last_login",
    cell: (u) => <DateTime value={u.last_login} />,
  },
]

export function UsersTab() {
  const setUserRole = useSetUserRole()
  const approveUser = useApproveUser()
  const disableUser = useDisableUser()
  const enableUser = useEnableUser()
  const billing = useAuth().version?.billing ?? false

  return (
    <>
      <AdminAction>
        <Button onClick={() => showDialog({ kind: "create-user" })}>
          <Plus />
          Create user
        </Button>
      </AdminAction>
      <ListPage
        storageKey="admin:users"
        query={adminUsersQuery}
        columns={billing ? [...USER_COLUMNS, BALANCE_COLUMN] : USER_COLUMNS}
        sort={{ by: "created_at", dir: "desc" }}
        noun="user"
        searchPlaceholder="Search users…"
        primary={{
          header: "User",
          sortField: "username",
          cell: (u) => (
            <span className="flex items-center gap-2 font-medium">
              <Avatar className="size-5.5">
                <AvatarFallback className="text-2xs">
                  {u.username.slice(0, 2).toUpperCase()}
                </AvatarFallback>
              </Avatar>
              {u.username}
            </span>
          ),
        }}
        rowKey={(u) => u.id}
        rowMenu={(u) => (
          <div className="flex justify-end">
            <DropdownMenu>
              <DropdownMenuTrigger
                render={<IconButton label="User actions" size="icon" className="size-7" />}
              >
                <MoreHorizontal className="size-4" />
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  onClick={() =>
                    setUserRole.mutate({
                      userId: u.id,
                      role: u.role === "admin" ? "member" : "admin",
                    })
                  }
                >
                  {u.role === "admin" ? (
                    <UserIcon className="size-4" />
                  ) : (
                    <ShieldCheck className="size-4" />
                  )}
                  {u.role === "admin" ? "Make member" : "Make admin"}
                </DropdownMenuItem>
                {u.status === "pending" && (
                  <DropdownMenuItem onClick={() => approveUser.mutate(u.id)}>
                    <Check className="size-4" />
                    Approve
                  </DropdownMenuItem>
                )}
                {u.status === "disabled" && (
                  <DropdownMenuItem onClick={() => enableUser.mutate(u.id)}>
                    <RotateCcw className="size-4" />
                    Enable
                  </DropdownMenuItem>
                )}
                {billing && (
                  <DropdownMenuItem
                    onClick={() => showDialog({ kind: "user-wallet", id: u.id, label: u.username })}
                  >
                    <Wallet className="size-4" />
                    Wallet
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem
                  onClick={() =>
                    showDialog({ kind: "reset-password", id: u.id, label: u.username })
                  }
                >
                  <KeyRound className="size-4" />
                  Reset password
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                {u.status === "pending" && (
                  <DropdownMenuItem variant="destructive" onClick={() => disableUser.mutate(u.id)}>
                    <X className="size-4" />
                    Reject
                  </DropdownMenuItem>
                )}
                {u.status === "active" && (
                  <DropdownMenuItem variant="destructive" onClick={() => disableUser.mutate(u.id)}>
                    <Ban className="size-4" />
                    Disable
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem
                  variant="destructive"
                  onClick={() => showDialog({ kind: "delete-user", id: u.id, label: u.username })}
                >
                  <Trash2 className="size-4" />
                  Delete user
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
        empty={{ icon: Users, title: "No users." }}
        filteredEmpty="No users match this filter."
        toolbarWhenEmpty
      />
    </>
  )
}
