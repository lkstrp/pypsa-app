import { ConfirmDialog } from "@/components/ConfirmDialog"
import { useDeleteDocument, useDocument } from "@/lib/api/queries"
import type { DialogRequest } from "@/lib/stores/dialogs"
import { clearStash } from "./drafts"

type DeleteRequest = Extract<DialogRequest, { kind: "delete-report" }>
type DiscardRequest = Extract<DialogRequest, { kind: "discard-tab" }>

export function DeleteReportConfirm({
  request,
  onOpenChange,
}: {
  request: DeleteRequest
  onOpenChange: (open: boolean) => void
}) {
  const remove = useDeleteDocument()
  return (
    <ConfirmDialog
      title="Delete report?"
      description={`“${request.label}” and everything written in it will be permanently deleted.`}
      confirmLabel="Delete report"
      cancelLabel="Keep report"
      action={() =>
        remove
          .mutateAsync({ projectId: request.projectId, id: request.id, kind: "report" })
          .then(() => clearStash(request.id))
      }
      onOpenChange={onOpenChange}
    />
  )
}

/**
 * The stop between a close and edits that live only in memory. The workspace
 * raises it only when a tab it would close is dirty.
 */
export function DiscardEditsConfirm({
  request,
  onOpenChange,
}: {
  request: DiscardRequest
  onOpenChange: (open: boolean) => void
}) {
  const reports = request.tabs.flatMap(({ desc }) => (desc.kind === "report" ? [desc] : []))
  const reportIds = reports.map((d) => d.reportId)
  const single = request.mode === "close" ? reports[0] : undefined
  // The warm cache, not a fetch: the tab being closed was just rendered from it.
  const { data: report } = useDocument(single?.projectId, single?.reportId)
  const name = report?.name?.trim()

  const description =
    request.mode === "close"
      ? `${name ? `“${name}”` : "This report"} has edits that could not be saved. Closing the tab discards them.`
      : request.mode === "replace"
        ? "This layout change closes tabs with edits that could not be saved. Going ahead discards those edits."
        : request.mode === "closeAssistant"
          ? "Some tabs the assistant placed have edits that could not be saved. Closing them discards those edits."
          : "Some tabs in this group have edits that could not be saved. Closing them discards those edits."

  const confirm = async () => {
    for (const id of reportIds) clearStash(id)
    request.discard()
  }

  return (
    <ConfirmDialog
      title={
        request.mode === "closeOthers"
          ? "Discard unsaved edits in other tabs?"
          : "Discard unsaved edits?"
      }
      description={description}
      confirmLabel="Discard changes"
      cancelLabel="Keep editing"
      action={confirm}
      onOpenChange={onOpenChange}
    />
  )
}
