/** The map's History section. */
import { DocumentHistory } from "@/features/documents"
import { useDocument } from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { useQueryClient } from "@tanstack/react-query"
import { flushMapDraft } from "./doc"
import type { MapDescriptor } from "./kind"

export function HistorySection({ desc }: { desc: MapDescriptor }) {
  const { data: map } = useDocument(desc.projectId, desc.mapId, { throwOnError: false })
  const qc = useQueryClient()
  if (!map) return null
  return (
    <DocumentHistory
      projectId={desc.projectId}
      documentId={desc.mapId}
      canRestore={canEdit(map.effective_role)}
      beforeRestore={() => flushMapDraft(qc, desc.mapId)}
    />
  )
}
