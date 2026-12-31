import { MoreHorizontal, Wallet } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Avatar, AvatarFallback } from "@/components/ui/avatar"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { IconButton } from "@/components/icon-button"
import {
  ADMIN_CHART,
  BALANCE_TONE_CLASS,
  METERS,
  UsageView,
  balanceTone,
  currentUtcMonth,
  meterLabel,
} from "@/features/usage"
import { useAdminUsage } from "@/lib/api/queries"
import { useMoney } from "@/lib/stores/auth"
import { showDialog } from "@/lib/stores/dialogs"
import { useState } from "react"

/** Every user's usage for one calendar month: totals, the daily chart and a per-user table. */
export function UsageTab() {
  const [month, setMonth] = useState<string | null>(null)
  const money = useMoney()
  const usage = useAdminUsage(month).data
  const selected = month ?? currentUtcMonth()
  const users = usage ? [...usage.users].sort((a, b) => b.total - a.total) : []
  const meters = usage ? METERS.filter((m) => usage.users.some((u) => m in u.by_meter)) : []
  return (
    <div className="pt-2">
      <UsageView
        month={selected}
        firstMonth={usage?.first_month ?? null}
        onMonthChange={setMonth}
        tiles={
          usage
            ? [
                { label: "Spent, all users", value: money(usage.total) },
                { label: "Outstanding credit", value: money(usage.outstanding_credit) },
              ]
            : undefined
        }
        daily={usage?.daily ?? []}
        currency={usage?.currency ?? ""}
        priced={usage?.priced ?? true}
        chartClassName={ADMIN_CHART}
      >
        {usage && (
          <Table className="mt-3.5">
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead className="text-right">Balance</TableHead>
                <TableHead className="text-right">Monthly credit</TableHead>
                {meters.map((m) => (
                  <TableHead key={m} className="hidden text-right md:table-cell">
                    {meterLabel(m)}
                  </TableHead>
                ))}
                <TableHead className="text-right">Spent</TableHead>
                <TableHead className="w-10" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {users.map((u) => (
                <TableRow key={u.user_id} variant="row">
                  <TableCell className="font-medium">
                    <span className="flex items-center gap-2">
                      <Avatar className="size-5.5">
                        <AvatarFallback className="text-2xs">
                          {u.username.slice(0, 2).toUpperCase()}
                        </AvatarFallback>
                      </Avatar>
                      {u.username}
                    </span>
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {u.no_limit ? (
                      <span className="text-muted-foreground">No limit</span>
                    ) : (
                      <span
                        className={BALANCE_TONE_CLASS[balanceTone(u.balance, u.monthly_credit)]}
                      >
                        {money(u.balance)}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="text-right text-muted-foreground tabular-nums">
                    {u.monthly_credit === null ? (
                      <Badge variant="muted">none</Badge>
                    ) : (
                      money(u.monthly_credit)
                    )}
                  </TableCell>
                  {meters.map((m) => (
                    <TableCell
                      key={m}
                      className="hidden text-right text-muted-foreground tabular-nums md:table-cell"
                    >
                      {money(u.by_meter[m] ?? 0)}
                    </TableCell>
                  ))}
                  <TableCell className="text-right font-medium tabular-nums">
                    {money(u.total)}
                  </TableCell>
                  <TableCell>
                    <DropdownMenu>
                      <DropdownMenuTrigger
                        render={<IconButton label="User actions" size="icon" className="size-7" />}
                      >
                        <MoreHorizontal className="size-4" />
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem
                          onClick={() =>
                            showDialog({ kind: "user-wallet", id: u.user_id, label: u.username })
                          }
                        >
                          <Wallet className="size-4" />
                          Wallet
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </UsageView>
    </div>
  )
}
