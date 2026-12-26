/** The chat bubble list for a feedback snapshot of a session without spans. */
import { Badge } from "@/components/ui/badge"
import type { AgentMessage, MessagePart } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

function shortSha(sha: string): string {
  return sha.slice(0, 7)
}

function PartView({ part }: { part: MessagePart }) {
  switch (part.type) {
    case "text":
      return part.text ? <p className="text-sm whitespace-pre-wrap">{part.text}</p> : null
    case "tool-call":
    case "run-ref":
      return (
        <Badge variant="outline" className="w-fit">
          {part.name}
        </Badge>
      )
    case "change-card":
      return (
        <p className="text-xs text-muted-foreground">
          {part.files.length} file{part.files.length === 1 ? "" : "s"}
          {part.from_tree && part.to_tree
            ? `, ${shortSha(part.from_tree)} → ${shortSha(part.to_tree)}`
            : ""}
        </p>
      )
    case "chart":
    case "chart-ref":
    case "table":
      return (
        <Badge variant="outline" className="w-fit">
          {part.type}: {part.title}
        </Badge>
      )
    case "document-ref":
      return (
        <Badge variant="outline" className="w-fit">
          {part.kind}: {part.name}
        </Badge>
      )
    case "ask":
      return (
        <Badge variant="outline" className="w-fit">
          ask: {part.questions.length} question{part.questions.length === 1 ? "" : "s"}
        </Badge>
      )
    case "answer":
      return (
        <Badge variant="outline" className="w-fit">
          answer: {part.key} = {part.values.join(", ")}
        </Badge>
      )
    default:
      return null
  }
}

function StatusChip({ status }: { status: AgentMessage["status"] }) {
  if (status === "complete") return null
  return (
    <Badge variant={status === "error" ? "destructive" : "outline"} className="w-fit">
      {status}
    </Badge>
  )
}

export function MessageList({ messages }: { messages: AgentMessage[] }) {
  return (
    <>
      {messages.map((message) => {
        const rightAligned = message.role !== "assistant"
        return (
          <div key={message.id} className={cn("flex flex-col gap-1", rightAligned ? "items-end" : "items-start")}>
            <div
              className={cn(
                "flex max-w-[80%] flex-col gap-1.5 rounded-lg px-3 py-2",
                rightAligned ? "bg-muted text-muted-foreground" : "",
              )}
            >
              {message.role === "event" && <span className="text-xs font-medium">resume</span>}
              {message.parts.map((part, i) => (
                <PartView key={i} part={part} />
              ))}
            </div>
            <StatusChip status={message.status} />
          </div>
        )
      })}
    </>
  )
}
