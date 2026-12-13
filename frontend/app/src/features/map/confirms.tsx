import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteMap } from "@/lib/api/queries"
import type { DialogRequest } from "@/stores/dialogs"
import { discardDraft } from "./doc"
import { groupsOf, useTabStore } from "@/workspace"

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
          const store = useTabStore.getState()
          for (const group of groupsOf(store))
            for (const entry of group.entries)
              if (entry.desc.kind === "map" && entry.desc.mapId === request.id)
                store.close(group.id, entry.key)
        })
      }
      onOpenChange={onOpenChange}
    />
  )
}
