/** The Rename/Delete dropdown of a chat session, shared by the history rows and the chat header title. */
import type { ReactElement } from "react"
import { Pencil, Trash2 } from "lucide-react"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { showDialog } from "@/lib/stores/dialogs"
import type { ChatHistorySession } from "./ChatHistoryPopover"

export function SessionMenu({
  session,
  trigger,
  onRename,
  onDeleted,
}: {
  session: ChatHistorySession
  trigger: ReactElement
  onRename: () => void
  /** Called once the delete confirm is opened. */
  onDeleted?: () => void
}) {
  return (
    <DropdownMenu>
      <DropdownMenuTrigger render={trigger} />
      <DropdownMenuContent align="end" onClick={(e) => e.stopPropagation()}>
        <DropdownMenuItem onClick={onRename}>
          <Pencil />
          Rename
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          variant="destructive"
          onClick={() => {
            showDialog({ kind: "delete-session", id: session.id, label: session.name })
            onDeleted?.()
          }}
        >
          <Trash2 />
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
