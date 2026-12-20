import { useEffect } from "react"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { isMac } from "@/lib/keys"
import { toggleChatHidden } from "./actions"
import { useLayoutStore } from "./layout/store"

/**
 * Mod+J collapses or restores the chat column, also from a text field.
 * Holding the key toggles once.
 * Inert in chat-only mode and below md.
 */
export function useChatKeys(): void {
  const chatOnly = useLayoutStore((s) => s.chatOnly)
  const mobile = useIsMobile()
  const off = chatOnly || mobile
  useEffect(() => {
    if (off) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey) return
      if (e.key.toLowerCase() !== "j") return
      e.preventDefault()
      if (e.repeat) return
      toggleChatHidden()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [off])
}
