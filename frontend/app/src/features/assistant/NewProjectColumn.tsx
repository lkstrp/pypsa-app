/** The all-projects page's assistant column, limited to starting a project. */
import { useState } from "react"
import { useNavigate } from "react-router"
import { AssistantHeader } from "./AssistantHeader"
import { NewChatComposer } from "./NewChatComposer"
import type { AssistantStatus } from "./thread"

const READY: AssistantStatus = { phrase: "ready", busy: false }
const THINKING: AssistantStatus = { phrase: "thinking", busy: true }

export default function NewProjectColumn() {
  const navigate = useNavigate()
  const [sending, setSending] = useState(false)
  return (
    <div
      data-testid="new-project-column"
      className="flex min-h-0 flex-col bg-ground text-ground-foreground md:h-full"
    >
      <div className="hidden md:block">
        <AssistantHeader status={sending ? THINKING : READY} />
      </div>
      <NewChatComposer
        onSendingChange={setSending}
        onStarted={(projectId) => navigate(`/projects/${projectId}`)}
      />
    </div>
  )
}
