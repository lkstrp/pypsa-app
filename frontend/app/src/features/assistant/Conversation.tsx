import { ArrowDown } from "lucide-react"
import type { ReactNode } from "react"
import {
  type GetTargetScrollTop,
  StickToBottom,
  useStickToBottomContext,
} from "use-stick-to-bottom"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { useFocusedMessage } from "./sessions"

interface ConversationProps {
  className?: string
  children?: ReactNode
}

/**
 * Log bottom padding (6px) plus one reply line (`text-thread`) for the reply to count as in view.
 */
const LOG_END_MIN_VISIBLE = 6 + 21

/**
 * Follow to the very bottom while the reply's last line stays in view there, else
 * stop with the log end at the viewport's bottom edge, so a footer as tall as the
 * pane never scrolls the live reply away. The library caches the result per
 * default target for a frame, which is safe: the log or the footer can only
 * change height if the total content height changes too.
 */
const logEndTarget: GetTargetScrollTop = (defaultTarget, { scrollElement, contentElement }) => {
  const log = contentElement.querySelector('[role="log"]')
  if (!log) return defaultTarget
  const logEnd = log.getBoundingClientRect().bottom - contentElement.getBoundingClientRect().top
  return logEnd - defaultTarget >= LOG_END_MIN_VISIBLE
    ? defaultTarget
    : logEnd - scrollElement.clientHeight
}

/**
 * Scroll surface for a chat log. Follows the bottom while content streams and
 * releases the moment the reader scrolls up. "Bottom" is the very end when the
 * footer fits under the log, otherwise the end of the log; loading, following
 * and the scroll-to-bottom button all use it.
 */
function Conversation({ className, children }: ConversationProps) {
  return (
    <StickToBottom
      data-slot="ai-conversation"
      initial="smooth"
      resize="smooth"
      targetScrollTop={logEndTarget}
      className={cn("relative min-h-0 flex-1", className)}
    >
      {children}
      <ScrollToBottomButton />
    </StickToBottom>
  )
}

/**
 * The live region, scoped to the messages so scroll chrome stays unannounced.
 * `footer` scrolls with the log, after it, but outside the live region. Following
 * shows it only while it fits under the log end; otherwise it sits below the fold.
 */
function ConversationContent({
  className,
  children,
  footer,
  narrow = false,
}: ConversationProps & { footer?: ReactNode; narrow?: boolean }) {
  // A short log starts at the top of the column.
  return (
    <StickToBottom.Content
      data-slot="ai-conversation-content"
      className={cn("flex min-h-full flex-col", narrow && "mx-auto w-full max-w-3xl")}
    >
      <div role="log" className={cn("flex flex-col gap-4 px-3.5 pt-2 pb-1.5", className)}>
        {children}
      </div>
      {footer}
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
      variant="outline"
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
