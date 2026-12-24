/** The Inputs board of a run folder, shown by its own tab and by the run that writes it. */
import type { ReactNode } from "react"
import { AddToReportMenu, AdjustInChat } from "@/features/assistant"
import { BoardView } from "@/features/boards"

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
      renderAdjust={(target) => <AdjustInChat projectId={projectId} target={target} />}
      renderExtra={(address) => <AddToReportMenu projectId={projectId} address={address} />}
    />
  )
}
