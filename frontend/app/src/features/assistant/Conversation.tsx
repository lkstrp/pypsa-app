import { ArrowDown } from "lucide-react"
import type { ReactNode, Ref } from "react"
import {
  StickToBottom,
  type StickToBottomContext,
  useStickToBottomContext,
} from "use-stick-to-bottom"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { useFocusedMessage } from "./sessions"

interface ConversationProps {
  className?: string
  children?: ReactNode
}

/** Scroll surface for a chat log, following the bottom until the reader scrolls up. */
function Conversation({
  className,
  children,
  contextRef,
}: ConversationProps & { contextRef?: Ref<StickToBottomContext> }) {
  return (
    <StickToBottom
      data-slot="ai-conversation"
      initial="smooth"
      resize="smooth"
      contextRef={contextRef}
      className={cn("relative min-h-0 flex-1", className)}
    >
      {children}
      <ScrollToBottomButton />
    </StickToBottom>
  )
}

/** The live region, scoped to the messages so scroll chrome stays unannounced. */
function ConversationContent({
  className,
  children,
  narrow = false,
}: ConversationProps & { narrow?: boolean }) {
  // A short log starts at the top of the column.
  return (
    <StickToBottom.Content
      data-slot="ai-conversation-content"
      className={cn("flex min-h-full flex-col", narrow && "mx-auto w-full max-w-160")}
    >
      <div role="log" className={cn("flex flex-col gap-4 px-3.5 pt-2 pb-1.5", className)}>
        {children}
      </div>
    </StickToBottom.Content>
  )
}

/** Jump back to the live end, only offered once the reader has left it. */
function ScrollToBottomButton() {
  const { isAtBottom, scrollToBottom } = useStickToBottomContext()
  if (isAtBottom) return null

  return (
    <Button
      data-slot="ai-conversation-scroll-button"
      // Opaque in both themes, since it floats over text.
      variant="knob"
      shape="pill"
      size="icon-sm"
      aria-label="Scroll to bottom"
      className="absolute bottom-4 left-1/2 -translate-x-1/2"
      onClick={() => scrollToBottom()}
    >
      <ArrowDown />
    </Button>
  )
}

/** Scrolls to a requested message, inside the conversation to release the follow-the-end lock. */
function ConversationFocus({
  projectId,
  sessionId,
  ready,
}: {
  projectId: string
  sessionId: string
  ready: unknown
}) {
  const { stopScroll } = useStickToBottomContext()
  useFocusedMessage(projectId, sessionId, ready, stopScroll)
  return null
}

export { Conversation, ConversationContent, ConversationFocus }
