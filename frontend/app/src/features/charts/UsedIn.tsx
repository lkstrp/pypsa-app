/** The other places a chart is used in, each linking there. */
import { Link } from "react-router"
import { Item } from "@/components/ui/item"
import type { Address, DocumentUse } from "@/lib/api/types"
import { cn } from "@/lib/utils"
import { addressTab, reveal, tabHref } from "@/workspace"

const HOLDER: Record<DocumentUse["holder"], string> = {
  board: "Board",
  report: "Report",
  chat: "Chat",
  layout: "Layout",
}

/** A board or report place, `<surface>#<section>/<item>`. */
function placeAddress(text: string): Address {
  const at = text.lastIndexOf("#")
  const [section, item] = text.slice(at + 1).split("/")
  return { surface: text.slice(0, at), section, item }
}

export function UsedIn({
  projectId,
  uses,
  onOpenSession,
  onLeave,
}: {
  projectId: string
  uses: DocumentUse[]
  onOpenSession: (sessionId: string) => void
  /** Called when a place is opened from here. */
  onLeave: () => void
}) {
  /** What a place's row renders as, nothing where there is nowhere to go. */
  const target = (use: DocumentUse) => {
    const address = use.address ? placeAddress(use.address) : null
    const tab = address && addressTab(address, projectId)
    if (address && tab) {
      return (
        <Link
          to={tabHref(tab.desc, tab.fields)}
          onClick={(e) => {
            const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
            if (!plain) return
            if (reveal(address, projectId)) e.preventDefault()
            onLeave()
          }}
        />
      )
    }
    const { session_id: sessionId } = use
    if (sessionId) {
      return (
        <button
          type="button"
          onClick={() => {
            onOpenSession(sessionId)
            onLeave()
          }}
        />
      )
    }
  }

  return (
    <div className="flex flex-col gap-1">
      <p className="text-xs font-medium text-muted-foreground">Also used in</p>
      {/* Out to 4px from the popover edge, which also leaves room for the focus ring. */}
      <ul className="-mx-2.5 flex max-h-40 flex-col overflow-y-auto px-1">
        {uses.map((use, i) => {
          const render = target(use)
          return (
            // Two chat uses can share every field.
            <li key={i}>
              <Item
                variant="panel"
                render={render}
                className={cn("flex-nowrap text-left", !render && "hover:bg-transparent")}
              >
                <span className="min-w-0 flex-1 truncate">{use.title}</span>
                <span className="shrink-0 text-caption text-muted-foreground">
                  {HOLDER[use.holder]}
                  {use.pinned && " · keeps its version"}
                </span>
              </Item>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
