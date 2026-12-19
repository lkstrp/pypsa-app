import { PanelRight } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { useLayoutStore } from "./layout/store"
import { toggleChat } from "./actions"
import { useChatShowing } from "./use-chat-showing"

/** Swaps the mobile view between stage and assistant. Desktop always shows both, so it renders nothing there. */
export function ChatToggle() {
  const isMobile = useIsMobile()
  const showing = useChatShowing()
  const chatOnly = useLayoutStore((s) => s.chatOnly)
  if (!isMobile || chatOnly) return null

  return (
    <IconButton
      label={showing ? "Show stage" : "Show assistant"}
      side="bottom"
      aria-pressed={showing}
      onClick={toggleChat}
      variant={showing ? "ghost" : "muted"}
      className="self-center"
    >
      <PanelRight className="size-4" />
    </IconButton>
  )
}
