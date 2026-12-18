import type { ComponentProps } from "react"
import { Card } from "@/components/ui/card"

/** Shared outer shell for a chat-rendered card: change cards, monitor cards
 * and subagent output cards all sit on the same rounded, bordered surface so
 * they read as one family in the chat pane. */
export function EmbedCard({ className, ...props }: ComponentProps<"div">) {
  return <Card variant="embed" className={className} {...props} />
}
