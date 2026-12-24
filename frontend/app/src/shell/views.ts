/** The views that open from the rail, in rail order. */
import { lazy, type ComponentType } from "react"
import { FolderTree, MessagesSquare, type LucideIcon } from "lucide-react"
import type { ViewId } from "./store"

export interface ViewProps {
  projectId: string
  onClose(): void
  /** A row or action of the view was used. */
  onPick(): void
}

export interface ViewDef {
  id: ViewId
  name: string
  Icon: LucideIcon
  component: ComponentType<ViewProps>
}

export const VIEWS: readonly ViewDef[] = [
  {
    id: "chats",
    name: "Chats",
    Icon: MessagesSquare,
    component: lazy(() =>
      import("@/features/assistant/ChatsView").then((m) => ({ default: m.ChatsView })),
    ),
  },
  {
    id: "explorer",
    name: "Explorer",
    Icon: FolderTree,
    component: lazy(() =>
      import("@/features/library/ExplorerView").then((m) => ({ default: m.ExplorerView })),
    ),
  },
]
