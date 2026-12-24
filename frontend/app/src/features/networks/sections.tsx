/** The network tab's Results, Map and Tables sections, each lazy loading its view so neither chunk loads until it is active. */
import { lazy } from "react"
import { AddToReportMenu, AdjustInChat } from "@/features/assistant"
import { BoardView } from "@/features/boards"
import type { NetworkDescriptor } from "./kind"

const NetworkPreview = lazy(() => import("@/features/networks/map/NetworkPreview"))
const TablesView = lazy(() => import("@/features/networks/tables/TablesView"))

export function ResultsSection({ entity }: { entity: NetworkDescriptor }) {
  return (
    <BoardView
      projectId={entity.projectId}
      kind="results"
      scopeId={entity.path}
      renderAdjust={(target) => <AdjustInChat projectId={entity.projectId} target={target} />}
      renderExtra={(address) => <AddToReportMenu projectId={entity.projectId} address={address} />}
    />
  )
}

export function MapSection({ entity }: { entity: NetworkDescriptor }) {
  return <NetworkPreview projectId={entity.projectId} path={entity.path} />
}

export function TablesSection({ entity }: { entity: NetworkDescriptor }) {
  return <TablesView projectId={entity.projectId} path={entity.path} />
}
