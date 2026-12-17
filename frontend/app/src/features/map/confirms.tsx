import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteMap } from "@/lib/api/queries"
import type { DialogRequest } from "@/lib/stores/dialogs"
import { discardDraft } from "./doc"
import { useLayoutStore } from "@/workspace"
import { listPanes } from "@/workspace/layout/model"

type DeleteRequest = Extract<DialogRequest, { kind: "delete-map" }>

export function DeleteMapConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteMap()
  return (
    <ConfirmDialog
      title="Delete map?"
      description={`“${request.label}” and its layers will be permanently deleted.`}
      confirmLabel="Delete map"
      cancelLabel="Keep map"
      action={() =>
        remove.mutateAsync(request.id).then(() => {
          // The deleted map must not PUT when its tabs close.
          discardDraft(request.id)
          // Not `closeTab`: the map is gone, so there is nothing for a discard stop to save.
          const store = useLayoutStore.getState()
          const slice = store.activeProjectId ? store.projects[store.activeProjectId] : undefined
          if (!slice) return
          for (const pane of listPanes(slice.history.present))
            for (const tab of pane.tabs)
              if (tab.ref.kind === "map" && tab.ref.id === request.id) store.close(tab.ref)
        })
      }
      onOpenChange={onOpenChange}
    />
  )
}
