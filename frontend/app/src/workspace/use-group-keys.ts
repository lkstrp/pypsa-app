import { useEffect } from "react"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { isMac, isTypingTarget } from "@/lib/keys"
import { newGroupFromFocused } from "./actions"

/**
 * Mod+\ opens the focused tab in a new group, outside text fields.
 * Inert below md, where the stage is one group.
 */
export function useGroupKeys(): void {
  const mobile = useIsMobile()
  useEffect(() => {
    if (mobile) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey) return
      if (e.key !== "\\" || isTypingTarget(e.target)) return
      e.preventDefault()
      if (!e.repeat) newGroupFromFocused()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [mobile])
}
