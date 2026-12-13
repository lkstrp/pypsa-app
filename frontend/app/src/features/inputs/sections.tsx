import { AddToReportMenu, requestChatMessage } from "@/features/assistant"
import { BoardView } from "@/features/boards"
import { AdjustPrompt } from "@/features/charts"
import { withCaption } from "@/lib/directive"
import type { InputsDescriptor } from "./kind"

export function BoardSection({ entity }: { entity: InputsDescriptor }) {
  const { projectId, run } = entity
  return (
    <BoardView
      projectId={projectId}
      kind="inputs"
      scopeId={run}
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
