import { useEffect } from "react"
import { useIsMobile } from "@/lib/hooks/use-mobile"
import { isMac } from "@/lib/keys"
import { toggleInspector } from "./actions"

/** Mod+I toggles the focused tab's inspector, except in a contenteditable (italic) and below md. */
export function useInspectorKeys(): void {
  const mobile = useIsMobile()
  useEffect(() => {
    if (mobile) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(isMac ? e.metaKey : e.ctrlKey) || e.altKey || e.shiftKey) return
      if (e.key.toLowerCase() !== "i") return
      if (e.target instanceof HTMLElement && e.target.isContentEditable) return
      e.preventDefault()
      if (e.repeat) return
      toggleInspector()
    }
    window.addEventListener("keydown", onKeyDown)
    return () => window.removeEventListener("keydown", onKeyDown)
  }, [mobile])
}
