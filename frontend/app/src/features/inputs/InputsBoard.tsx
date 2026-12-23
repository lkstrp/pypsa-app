/** The Inputs board of a run folder, shown by its own tab and by the run that writes it. */
import type { ReactNode } from "react"
import { AddToReportMenu, requestChatMessage } from "@/features/assistant"
import { BoardView } from "@/features/boards"
import { AdjustPrompt } from "@/features/charts"
import { withCaption } from "@/lib/directive"

export function InputsBoard({
  projectId,
  folder,
  refetchInterval,
  notFound,
}: {
  projectId: string
  folder: string
  refetchInterval?: number | false
  notFound?: ReactNode
}) {
  return (
    <BoardView
      projectId={projectId}
      kind="inputs"
      scopeId={folder}
      refetchInterval={refetchInterval}
      notFound={notFound}
      renderAdjust={(figure, board) => (
        <AdjustPrompt
          title={figure.title}
          target={{
            surface: "board",
            board: board.scope_kind,
            scopeId: board.scope_id,
            boardName: `Inputs of ${board.name}`,
            entryId: figure.entry_id,
          }}
          onSend={(message) => requestChatMessage(projectId, message)}
        />
      )}
      renderExtra={(figure, payload) => (
        <AddToReportMenu
          projectId={projectId}
          block={withCaption(payload.directive, figure.gist)}
        />
      )}
    />
  )
}
