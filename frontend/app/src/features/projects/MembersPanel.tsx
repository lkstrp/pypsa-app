/**
 * A project's membership: who's on it, in what role, and — for an owner — the
 * controls to add, promote/demote or remove someone. Everyone else sees the
 * same list with the role read off as a badge, no controls.
 */
import { Trash2 } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Avatar, AvatarFallback, AvatarImage } from "@/components/ui/avatar"
import { Badge } from "@/components/ui/badge"
import { Spinner } from "@/components/ui/spinner"
import type { ProjectResponse } from "@/lib/api/types"
import { useChangeMemberRole, useProjectMembers, useRemoveMember } from "@/lib/api/queries"
import { canOwn, ROLE_LABEL } from "@/lib/roles"
import { useAuth } from "@/lib/stores/auth"
import { AddMemberForm } from "./AddMemberForm"
import { RoleSelect } from "./RoleSelect"

export function MembersPanel({ project }: { project: ProjectResponse }) {
  const { user } = useAuth()
  const isOwner = canOwn(project.effective_role)
  const { data, isLoading } = useProjectMembers(project.id)
  const changeRole = useChangeMemberRole(project.id)
  const removeMember = useRemoveMember(project.id)

  const members = data?.data ?? []

  return (
    <div className="flex flex-col gap-4">
      {isOwner && <AddMemberForm projectId={project.id} members={members} />}
      {isLoading ? (
        <Spinner className="py-4" />
      ) : (
        <ul className="flex flex-col divide-y">
          {members.map((m) => (
            <li key={m.user.id} className="flex items-center gap-3 py-2">
              <Avatar size="sm">
                <AvatarImage src={m.user.avatar_url ?? undefined} />
                <AvatarFallback className="text-xs">
                  {m.user.username.slice(0, 2).toUpperCase()}
                </AvatarFallback>
              </Avatar>
              <span className="flex-1 truncate text-sm font-medium">
                {m.user.username}
                {m.user.id === user?.id && (
                  <Badge variant="outline" className="ml-2">
                    You
                  </Badge>
                )}
              </span>
              {isOwner ? (
                <>
                  <RoleSelect
                    value={m.role}
                    onChange={(r) => changeRole.mutate({ userId: m.user.id, role: r })}
                    aria-label={`Role for ${m.user.username}`}
                  />
                  <IconButton
                    label={`Remove ${m.user.username}`}
                    onClick={() => removeMember.mutate(m.user.id)}
                  >
                    <Trash2 className="size-4" />
                  </IconButton>
                </>
              ) : (
                <Badge variant="secondary">{ROLE_LABEL[m.role]}</Badge>
              )}
            </li>
          ))}
          {members.length === 0 && (
            <li className="py-4 text-center text-sm text-muted-foreground">No members yet.</li>
          )}
        </ul>
      )}
    </div>
  )
}
