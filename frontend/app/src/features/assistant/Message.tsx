import { createContext, useContext } from "react"
import type { ReactNode } from "react"
import { Item } from "@/components/ui/item"
import { cn } from "@/lib/utils"

type MessageRole = "user" | "assistant"

const RoleContext = createContext<MessageRole>("assistant")

interface MessageProps {
  from: MessageRole
  /** The message's id, for scrolling to it. */
  id?: string
  className?: string
  children?: ReactNode
}

/** One turn. User turns sit at the right edge in a bubble, assistant turns run the full width. */
function Message({ from, id, className, children }: MessageProps) {
  return (
    <RoleContext.Provider value={from}>
      <div
        data-slot="ai-message"
        data-from={from}
        data-message-id={id}
        className={cn("flex w-full justify-start", className)}
      >
        {children}
      </div>
    </RoleContext.Provider>
  )
}

interface MessageContentProps {
  className?: string
  children?: ReactNode
}

/** Turn body. The user gets a bubble, the assistant unboxed prose on the ground. */
function MessageContent({ className, children }: MessageContentProps) {
  const role = useContext(RoleContext)

  if (role === "user") {
    return (
      <Item
        variant="bubble"
        data-slot="ai-message-content"
        className={cn(
          "w-fit max-w-6/7 min-w-0 text-thread wrap-anywhere whitespace-pre-wrap",
          className,
        )}
      >
        {children}
      </Item>
    )
  }

  return (
    <div data-slot="ai-message-content" className={cn("w-full min-w-0 text-thread", className)}>
      {children}
    </div>
  )
}

export { Message, MessageContent }
