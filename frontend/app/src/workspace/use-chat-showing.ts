/** Whether the assistant is showing, beside or over the content above `md`, by the mobile view below, and always while chat-only. */
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useLayoutStore } from "./layout/store"
import { useClosedByWindow } from "./window-fit"

export function useChatShowing(): boolean {
  const isMobile = useIsMobile()
  const mobileChat = useLayoutStore((s) => s.frame.mobileView === "chat")
  const chatHidden = useLayoutStore((s) => s.frame.chatHidden)
  const chatOnly = useLayoutStore((s) => s.chatOnly)
  const floating = useLayoutStore((s) => s.floating.chat)
  const closed = useClosedByWindow("chat")
  return chatOnly || (isMobile ? mobileChat : floating || (!chatHidden && !closed))
}
