/** The Chats view, one row per session of the project. */
import { Loader2, MessageSquare, SquarePen } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Row } from "@/components/list-rows"
import { Spinner } from "@/components/ui/spinner"
import { ViewPanel } from "@/components/view-panel"
import { useProject } from "@/lib/api/queries"
import { formatRelativeShort } from "@/lib/format"
import { canEdit } from "@/lib/roles"
import { requestNewChat, requestSession, useProjectSessions } from "./sessions"

export function ChatsView({
  projectId,
  onClose,
  onPick,
}: {
  projectId: string
  onClose: () => void
  onPick: () => void
}) {
  const { data: project } = useProject(projectId)
  const canStart = !project || canEdit(project.effective_role)
  const { sessions, activeId } = useProjectSessions(projectId)

  return (
    <ViewPanel
      title="Chats"
      onClose={onClose}
      actions={
        <IconButton
          label="New chat"
          variant="muted"
          disabled={!canStart}
          onClick={() => {
            requestNewChat(projectId)
            onPick()
          }}
        >
          <SquarePen />
        </IconButton>
      }
    >
      {!sessions ? (
        <Spinner />
      ) : sessions.length === 0 ? (
        <p className="px-2 py-1 text-panel text-muted-foreground">No chats yet</p>
      ) : (
        <div className="flex flex-col gap-px">
          {sessions.map((session) => (
            <Row
              key={session.id}
              variant="view"
              active={session.id === activeId}
              title={session.name}
              icon={
                session.running ? (
                  <Loader2 className="size-3.5 animate-spin" role="img" aria-label="Running" />
                ) : (
                  <MessageSquare className="size-3.5 text-muted-foreground" />
                )
              }
              label={session.name}
              trailing={
                <span className="text-2xs text-muted-foreground">
                  {formatRelativeShort(session.updated_at)}
                </span>
              }
              onClick={() => {
                requestSession(projectId, session.id)
                onPick()
              }}
            />
          ))}
        </div>
      )}
    </ViewPanel>
  )
}
