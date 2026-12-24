/** The Adjust control wired to the project's chat. */
import { useContext } from "react"
import { AdjustPrompt, type AdjustTarget } from "@/features/charts"
import { ChatSessionContext } from "./chat-project"
import { requestChatMessage, requestSession } from "./sessions"

export function AdjustInChat({
  projectId,
  target,
  variant,
}: {
  projectId: string
  target: AdjustTarget
  variant?: "button" | "icon"
}) {
  const sessionId = useContext(ChatSessionContext)
  return (
    <AdjustPrompt
      projectId={projectId}
      sessionId={sessionId}
      target={target}
      variant={variant}
      onSend={(message) => requestChatMessage(projectId, message)}
      onOpenSession={(id) => requestSession(projectId, id)}
    />
  )
}
