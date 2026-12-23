import { useEffect, useRef, useState } from "react"
import { copyToClipboard } from "@/lib/clipboard"

/** `copyToClipboard` plus a `copied` flag that holds for 1.5 s after a successful copy. */
export function useCopied() {
  const [copied, setCopied] = useState(false)
  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined)
  useEffect(() => () => clearTimeout(resetTimer.current), [])

  const copy = async (...args: Parameters<typeof copyToClipboard>) => {
    if (await copyToClipboard(...args)) {
      setCopied(true)
      clearTimeout(resetTimer.current)
      resetTimer.current = setTimeout(() => setCopied(false), 1500)
    }
  }
  return { copied, copy }
}
