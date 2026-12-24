import { createPortal } from "react-dom"
import { Spinner } from "@/components/ui/spinner"
import { Surface } from "@/components/ui/surface"
import { IconButton } from "@/components/icon-button"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import type { AssistantStatus } from "./thread"

/** A floating pill that shows what the agent is doing while the chat column is hidden; Stop shows only with `onStop`. */
export function HiddenAgentStatus({
  status,
  onStop,
}: {
  status: AssistantStatus
  onStop?: () => void
}) {
  const chatKey = useShortcutLabel("chat.toggle")
  return createPortal(
    <Surface
      variant="pill"
      role="status"
      className="fixed bottom-6 left-20 z-pinned flex items-center gap-2 py-1.5 pr-2 pl-3 text-sm"
    >
      <Spinner delay={0} className="h-auto [&_svg]:size-3.5" />
      <span>Agent is {status.phrase}</span>
      {chatKey && <span className="text-muted-foreground">{chatKey} chat</span>}
      {onStop && (
        <IconButton label="Stop" variant="muted" onClick={onStop}>
          <svg viewBox="0 0 24 24" className="size-3.5" aria-hidden="true">
            <rect x="7" y="7" width="10" height="10" rx="2" fill="currentColor" />
          </svg>
        </IconButton>
      )}
    </Surface>,
    document.body,
  )
}
