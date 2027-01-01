/** Adds a member in two steps, so the owner sees who was found before adding them. */
import { useId, useState } from "react"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Button } from "@/components/ui/button"
import { Field, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import type { ProjectMemberResponse } from "@/lib/api/types"
import { useAddMember, useLookupMember } from "@/lib/api/queries"
import type { ProjectRole } from "@/lib/roles"
import { RoleSelect } from "./RoleSelect"

export function AddMemberForm({
  projectId,
  members,
}: {
  projectId: string
  members: ProjectMemberResponse[]
}) {
  const inputId = useId()
  const [text, setText] = useState("")
  const [role, setRole] = useState<ProjectRole>("viewer")
  const lookup = useLookupMember(projectId)
  const addMember = useAddMember(projectId)

  const busy = lookup.isPending || addMember.isPending
  const found = lookup.data
  const isMember = members.some((m) => m.user.id === found?.id)

  const find = (event: React.FormEvent) => {
    event.preventDefault()
    const q = text.trim()
    if (!q) return
    setRole("viewer")
    lookup.mutate(q)
  }

  const add = (userId: string) =>
    addMember.mutate(
      { user_id: userId, role },
      {
        onSuccess: () => {
          setText("")
          lookup.reset()
        },
      },
    )

  return (
    <div className="flex flex-col gap-3">
      <form onSubmit={find}>
        <Field>
          <FieldLabel htmlFor={inputId}>Full username or email</FieldLabel>
          <div className="flex items-center gap-2">
            <Input
              id={inputId}
              autoComplete="off"
              value={text}
              disabled={busy}
              onChange={(e) => {
                setText(e.target.value)
                lookup.reset()
              }}
            />
            <Button type="submit" variant="outline" disabled={busy || !text.trim()}>
              Find
            </Button>
          </div>
        </Field>
      </form>
      {found === null && (
        <p role="status" className="text-sm text-muted-foreground">
          Nobody found with this name or address.
        </p>
      )}
      {found && (
        <div className="flex flex-wrap items-center gap-3">
          <Avatar size="sm">
            <AvatarImage src={found.avatar_url ?? undefined} />
            <AvatarFallback className="text-xs">
              {found.username.slice(0, 2).toUpperCase()}
            </AvatarFallback>
          </Avatar>
          {/* min-w keeps phone widths from squeezing the name away. */}
          <div className="min-w-32 flex-1">
            <p className="truncate text-sm font-medium">{found.username}</p>
            {found.email && <p className="truncate text-xs text-muted-foreground">{found.email}</p>}
          </div>
          {isMember ? (
            <span className="text-sm text-muted-foreground">Already a member</span>
          ) : (
            <div className="flex items-center gap-2">
              <RoleSelect value={role} onChange={setRole} aria-label="Role to add" />
              <Button
                type="button"
                variant="outline"
                disabled={addMember.isPending}
                onClick={() => add(found.id)}
              >
                Add member
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
