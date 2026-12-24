import type { ComponentProps } from "react"
import { Card } from "@/components/ui/card"

/** Shared outer shell of a chat-rendered card. */
export function EmbedCard({ className, ...props }: ComponentProps<"div">) {
  return <Card variant="embed" className={className} {...props} />
}
