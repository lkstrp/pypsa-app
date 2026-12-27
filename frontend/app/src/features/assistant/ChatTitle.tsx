import { useState } from "react"
import { ChevronDown } from "lucide-react"
import { RenameInput } from "@/components/rename-input"
import { Surface } from "@/components/ui/surface"
import { useProject, useUpdateAgentSession } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import type { ChatHistorySession } from "./ChatHistoryPopover"
import { SessionMenu } from "./SessionMenu"
import { useProjectSessions } from "./sessions"

/** The shown chat's name, with a chevron menu for an editor and plain text for a viewer. */
export function ChatTitle({ projectId }: { projectId: string }) {
  // The title has no boundary of its own, so a failed read leaves it empty.
  const { sessions, activeId } = useProjectSessions(projectId, { throwOnError: false })
  const { data: project } = useProject(projectId, { throwOnError: false })
  if (activeId === undefined) return null
  const session = sessions?.find((s) => s.id === activeId)
  if (!session) return <span className="truncate">New chat</span>
  if (project && !canEdit(project.effective_role))
    return <span className="truncate">{session.name}</span>
  return <EditableTitle key={session.id} session={session} />
}

function EditableTitle({ session }: { session: ChatHistorySession }) {
  const [renaming, setRenaming] = useState(false)
  const update = useUpdateAgentSession(session.id)
  // Keep the menu mounted during rename, or Base UI's focus-restore races autoFocus and a spurious blur cancels it.
  return (
    <>
      {renaming && (
        <RenameInput
          initial={session.name}
          label="Session name"
          onDone={(value) => {
            setRenaming(false)
            const name = value?.trim()
            if (name && name !== session.name) update.mutate({ name })
          }}
        />
      )}
      <span className={renaming ? "hidden" : "flex min-w-0"}>
        <SessionMenu
          session={session}
          onRename={() => setRenaming(true)}
          trigger={
            <Surface
              variant="inline"
              render={<button type="button" />}
              className="flex min-w-0 cursor-pointer items-center gap-1 focus-visible:outline-2 focus-visible:outline-ring"
            >
              <span className="truncate">{session.name}</span>
              <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
            </Surface>
          }
        />
      </span>
    </>
  )
}
