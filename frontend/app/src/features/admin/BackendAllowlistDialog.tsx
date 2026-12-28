/**
 * Editing a backend's allowlist, a checked set of users saved in one atomic PUT.
 */
import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { DialogBody } from "@/components/DialogBody"
import { SearchInput } from "@/components/list-controls"
import { Checkbox } from "@/components/ui/checkbox"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Item } from "@/components/ui/item"
import { Spinner } from "@/components/ui/spinner"
import type { DialogProps } from "@/lib/stores/dialogs"
import { useAdminBackends, useAdminUsers, useSetBackendAllowlist } from "@/lib/api/queries"

export function BackendAllowlistDialog({
  request,
  onOpenChange,
}: DialogProps<"backend-allowlist">) {
  const { id: backendId, label } = request
  const { data: backends, isLoading: backendsLoading } = useAdminBackends()
  const { data: userList, isLoading: usersLoading } = useAdminUsers()
  const setAllowlist = useSetBackendAllowlist()

  const backend = backends?.find((b) => b.id === backendId)
  const users = userList?.data ?? []

  const [checked, setChecked] = useState<Set<string> | null>(null)
  const [filter, setFilter] = useState("")

  // Seeds the checked set once the backend's current allowlist has loaded;
  // `checked` then stays the source of truth for the rest of the dialog's life.
  useEffect(() => {
    if (backend && checked === null) {
      setChecked(new Set(backend.allowlist_user_ids))
    }
  }, [backend, checked])

  const toggle = (userId: string, isChecked: boolean) => {
    setChecked((prev) => {
      const next = new Set(prev)
      if (isChecked) next.add(userId)
      else next.delete(userId)
      return next
    })
  }

  const query = filter.trim().toLowerCase()
  const filteredUsers = query
    ? users.filter(
        (u) =>
          u.username.toLowerCase().includes(query) || (u.email ?? "").toLowerCase().includes(query),
      )
    : users

  const save = () => {
    setAllowlist.mutate(
      { backendId, userIds: [...(checked ?? new Set())] },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  const loading = backendsLoading || usersLoading || checked === null

  const count = checked?.size ?? 0
  const closed = backend?.open_to_members === false

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Access to “{label}”</DialogTitle>
          <DialogDescription>
            Only checked members can run on this backend.{" "}
            {closed
              ? "With nobody checked, only admins can."
              : "With nobody checked, every member can."}
          </DialogDescription>
        </DialogHeader>
        {loading ? (
          <Spinner className="py-8" />
        ) : (
          <>
            <SearchInput
              aria-label="Search users"
              placeholder="Search by username or email"
              value={filter}
              onChange={setFilter}
            />
            <DialogBody className="max-h-80">
              <div className="flex flex-col gap-0.5">
                {filteredUsers.map((u) => (
                  <Item
                    key={u.id}
                    variant="row"
                    size="xs"
                    className="flex-nowrap"
                    render={<label />}
                  >
                    <Checkbox
                      aria-label={u.username}
                      checked={checked?.has(u.id) ?? false}
                      onCheckedChange={(isChecked) => toggle(u.id, isChecked)}
                    />
                    <span className="max-w-1/2 shrink-0 truncate font-medium">{u.username}</span>
                    {u.email && (
                      <span className="ml-auto truncate text-xs text-muted-foreground">
                        {u.email}
                      </span>
                    )}
                  </Item>
                ))}
                {filteredUsers.length === 0 && (
                  <p className="py-4 text-center text-sm text-muted-foreground">No users match.</p>
                )}
              </div>
            </DialogBody>
          </>
        )}
        <DialogFooter>
          <div className="flex items-center gap-2 md:mr-auto">
            <Button
              type="button"
              variant="muted"
              onClick={() => setChecked(new Set())}
              disabled={loading || count === 0}
            >
              Clear all
            </Button>
            <span className="text-xs text-muted-foreground tabular-nums">
              {count > 0 ? `${count} selected` : closed ? "Admins only" : "Everyone"}
            </span>
          </div>
          <DialogClose render={<Button variant="outline" className="min-w-24" />}>
            Cancel
          </DialogClose>
          <Button
            type="button"
            className="min-w-24"
            disabled={loading || setAllowlist.isPending}
            onClick={save}
          >
            {setAllowlist.isPending && <Loader2 className="size-4 animate-spin" />}
            Save
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
