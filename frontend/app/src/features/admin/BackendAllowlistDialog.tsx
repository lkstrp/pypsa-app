/**
 * Editing who can run on a backend, every member or a checked set of users, saved in
 * one atomic PUT.
 */
import { useEffect, useState } from "react"
import { Loader2 } from "lucide-react"
import { DialogBody } from "@/components/DialogBody"
import { SearchInput } from "@/components/list-controls"
import { ErrorState } from "@/components/list-rows"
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
import { Label } from "@/components/ui/label"
import { Spinner } from "@/components/ui/spinner"
import { Switch } from "@/components/ui/switch"
import type { BackendResponse } from "@/lib/api/types"
import type { DialogProps } from "@/lib/stores/dialogs"
import {
  USER_LOOKUP,
  buildFilterQ,
  useAdminBackends,
  useAdminUsers,
  useSetBackendAllowlist,
} from "@/lib/api/queries"
import { useDebounced } from "@/lib/use-debounced"

type ListedUser = BackendResponse["allowlist_users"][number]

interface Draft {
  restricted: boolean
  signupClosed: boolean
  checked: Set<string>
  /** The users listed on opening, who lead the list. */
  listed: ListedUser[]
  /** Other users toggled since, shown even when the server's page lacks them. */
  toggled: ListedUser[]
}

export function BackendAllowlistDialog({
  request,
  onOpenChange,
}: DialogProps<"backend-allowlist">) {
  const { id: backendId, label } = request
  // Both reads fail inside the dialog, so an error never costs the edits.
  const backends = useAdminBackends({ throwOnError: false })
  const setAllowlist = useSetBackendAllowlist()

  const [draft, setDraft] = useState<Draft | null>(null)
  const [query, setQuery] = useState("")

  // Saving replaces the whole list, so a cached one could bring a removed user back.
  const fresh =
    backends.isFetchedAfterMount && !backends.isFetching && !backends.isError
      ? backends.data?.find((b) => b.id === backendId)
      : undefined

  // Seeds once, so a later refetch never overwrites the edits.
  useEffect(() => {
    if (fresh && draft === null) {
      setDraft({
        restricted: fresh.restricted,
        signupClosed: fresh.signup_closed,
        checked: new Set(fresh.allowlist_users.map((u) => u.id)),
        listed: fresh.allowlist_users,
        toggled: [],
      })
    }
  }, [fresh, draft])

  const toggle = (user: ListedUser, isChecked: boolean) => {
    setDraft((prev) => {
      if (!prev) return prev
      const checked = new Set(prev.checked)
      if (isChecked) checked.add(user.id)
      else checked.delete(user.id)
      const known = [...prev.listed, ...prev.toggled].some((u) => u.id === user.id)
      return { ...prev, checked, toggled: known ? prev.toggled : [...prev.toggled, user] }
    })
  }

  const save = () => {
    if (!draft) return
    setAllowlist.mutate(
      { backendId, restricted: draft.restricted, userIds: [...draft.checked] },
      { onSuccess: () => onOpenChange(false) },
    )
  }

  const count = draft?.checked.size ?? 0
  const showsList = draft !== null && (draft.restricted || draft.signupClosed)

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Access to “{label}”</DialogTitle>
          <DialogDescription>
            {draft?.signupClosed
              ? "Open sign-up is on, so only checked users can run on this backend. Admins always can."
              : "Choose who can run on this backend. Admins always can."}
          </DialogDescription>
        </DialogHeader>
        {draft === null &&
          (backends.isError && !backends.isFetching ? (
            <ErrorState
              className="px-0"
              error={backends.error}
              onRetry={() => void backends.refetch()}
            />
          ) : (
            <Spinner className="py-8" />
          ))}
        {draft && (
          <div className="flex items-start justify-between gap-4">
            <div className="flex flex-col gap-0.5">
              <Label htmlFor="backend-open">Open to every member</Label>
              <span id="backend-open-hint" className="text-xs text-muted-foreground">
                {draft.signupClosed
                  ? "Applies once open sign-up is off."
                  : "When off, only the users you choose can use it."}
              </span>
            </div>
            <Switch
              id="backend-open"
              aria-describedby="backend-open-hint"
              checked={!draft.restricted}
              onCheckedChange={(open) => setDraft({ ...draft, restricted: !open })}
            />
          </div>
        )}
        {showsList && (
          <UserChecklist draft={draft} query={query} onQueryChange={setQuery} onToggle={toggle} />
        )}
        <DialogFooter>
          {showsList && (
            <div className="flex items-center gap-2 md:mr-auto">
              <Button
                type="button"
                variant="muted"
                onClick={() => setDraft({ ...draft, checked: new Set() })}
                disabled={count === 0}
              >
                Clear all
              </Button>
              <span className="text-xs text-muted-foreground tabular-nums">
                {count > 0 ? `${count} selected` : "Admins only"}
              </span>
            </div>
          )}
          <DialogClose render={<Button variant="outline" className="min-w-24" />}>
            Cancel
          </DialogClose>
          <Button
            type="button"
            className="min-w-24"
            disabled={draft === null || setAllowlist.isPending}
            onClick={save}
          >
            {setAllowlist.isPending && <Loader2 className="size-4 animate-spin" />}
            Save access
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/**
 * The users listed on opening, then the server's page of the others, narrowed by the
 * search. A toggled user keeps their row in the page, or goes ahead of it when absent.
 */
function UserChecklist({
  draft,
  query,
  onQueryChange,
  onToggle,
}: {
  draft: Draft
  query: string
  onQueryChange: (query: string) => void
  onToggle: (user: ListedUser, isChecked: boolean) => void
}) {
  const all = useAdminUsers(USER_LOOKUP, { throwOnError: false })
  // The lookup holds one page, so a search asks the server to reach every user.
  const searchQ = buildFilterQ(useDebounced(query, 200), {})
  const searched = useAdminUsers(
    { ...USER_LOOKUP, filter_q: searchQ },
    { enabled: searchQ !== undefined, throwOnError: false },
  )
  const active = searchQ === undefined ? all : searched
  // Until the server answers a search, the first page is narrowed in the browser.
  const page = active.data ?? all.data

  const needle = query.trim().toLowerCase()
  const matches = (u: { username: string; email?: string | null }) =>
    u.username.toLowerCase().includes(needle) || (u.email ?? "").toLowerCase().includes(needle)
  const listedIds = new Set(draft.listed.map((u) => u.id))
  const pageIds = new Set(page?.data.map((u) => u.id))
  const rows: ListedUser[] = [
    ...draft.listed,
    ...draft.toggled.filter((u) => !pageIds.has(u.id)),
    ...(page?.data ?? [])
      .filter((u) => !listedIds.has(u.id))
      .map(({ id, username, email }) => ({ id, username, email: email ?? null })),
  ].filter(matches)

  return (
    <>
      <SearchInput
        aria-label="Search users"
        placeholder="Search by username or email"
        value={query}
        onChange={onQueryChange}
      />
      <DialogBody className="max-h-80">
        <div className="flex flex-col gap-0.5">
          {rows.map((u) => (
            <Item key={u.id} variant="row" size="xs" className="flex-nowrap" render={<label />}>
              <Checkbox
                aria-label={u.username}
                checked={draft.checked.has(u.id)}
                onCheckedChange={(isChecked) => onToggle(u, isChecked)}
              />
              <span className="max-w-1/2 shrink-0 truncate font-medium">{u.username}</span>
              {u.email && (
                <span className="ml-auto truncate text-xs text-muted-foreground">{u.email}</span>
              )}
            </Item>
          ))}
          {active.isLoading && <Spinner className="py-4" />}
          {active.isError && !active.data && !active.isFetching && (
            <ErrorState
              className="px-0"
              error={active.error}
              onRetry={() => void active.refetch()}
            />
          )}
          {active.data && rows.length === 0 && (
            <p className="py-4 text-center text-sm text-muted-foreground">No users match.</p>
          )}
        </div>
      </DialogBody>
      {active.data && active.data.meta.total > active.data.data.length && (
        <p className="text-xs text-muted-foreground tabular-nums">
          Showing the first {active.data.data.length} of {active.data.meta.total} users. Search to
          find the others.
        </p>
      )}
    </>
  )
}
