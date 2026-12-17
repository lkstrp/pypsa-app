/**
 * The session page's Chat tab, rendering the conversation from `useMessages`
 * through the shared `MessageList`.
 */
import { ErrorState } from "@/components/states"
import { useMessages } from "@/lib/api/queries"
import { MessageList } from "./MessageList"

interface ChatTabProps {
  sessionId: string
}

export function ChatTab({ sessionId }: ChatTabProps) {
  const { data: messages, isPending, error, refetch } = useMessages(sessionId)

  if (error && !messages) return <ErrorState error={error} refetch={refetch} />
  if (isPending) {
    return <p className="p-4 text-sm text-muted-foreground">Loading chat…</p>
  }
  if (!messages || messages.length === 0) {
    return <p className="p-4 text-sm text-muted-foreground">No messages yet.</p>
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-auto p-4">
      <MessageList messages={messages} />
    </div>
  )
}
