/** Whether the assistant is showing, always above `md` and by the mobile view below. */
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useLayoutStore } from "./layout/store"

export function useChatShowing(): boolean {
  const isMobile = useIsMobile()
  const mobileChat = useLayoutStore((s) => s.frame.mobileView === "chat")
  return !isMobile || mobileChat
}
