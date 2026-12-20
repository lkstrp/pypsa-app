/** Whether the assistant is showing: unless hidden above `md`, by the mobile view below, and always while chat-only. */
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useLayoutStore } from "./layout/store"

export function useChatShowing(): boolean {
  const isMobile = useIsMobile()
  const mobileChat = useLayoutStore((s) => s.frame.mobileView === "chat")
  const chatHidden = useLayoutStore((s) => s.frame.chatHidden)
  const chatOnly = useLayoutStore((s) => s.chatOnly)
  return chatOnly || (isMobile ? mobileChat : !chatHidden)
}
