/** Download a project's git history as a bundle, with the command that fetches it into a clone. */
import { Check, Copy } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { useProjectWorkflow } from "@/lib/api/queries"
import type { DialogProps } from "@/lib/stores/dialogs"
import { useCopied } from "@/lib/use-copied"

export function DownloadHistoryDialog({ request, onOpenChange }: DialogProps<"download-history">) {
  const { projectId } = request
  const { data: workflow } = useProjectWorkflow(projectId)
  const branch = workflow?.history_branch
  // Only a failed fill means there is no history yet, any other error says why it is unavailable.
  const unavailable = workflow?.status === "failed" ? null : workflow?.error

  return (
    <Dialog open onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Download history</DialogTitle>
          {branch && (
            <DialogDescription>
              Move the downloaded file into a clone of the repository the project started from, or
              into an empty one if it has no model, and run this there:
            </DialogDescription>
          )}
          {workflow && !branch && (
            <DialogDescription>
              {unavailable ?? "This project has no history yet."}
            </DialogDescription>
          )}
        </DialogHeader>
        {!workflow && <Spinner className="py-8" />}
        {branch && <FetchCommand branch={branch} />}
        {workflow?.status === "failed" && workflow.error && (
          <p className="text-sm break-words text-muted-foreground">{workflow.error}</p>
        )}
        <DialogFooter>
          <DialogClose render={<Button variant="outline" className="min-w-24" />}>
            Close
          </DialogClose>
          {branch && (
            <Button
              className="min-w-24"
              nativeButton={false}
              render={<a href={`/api/v1/projects/${projectId}/history/bundle`} download />}
            >
              Download history
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function FetchCommand({ branch }: { branch: string }) {
  const { copied, copy } = useCopied()
  const command = `git fetch ${branch.replaceAll("/", "-")}.bundle ${branch}:${branch}`

  return (
    <Card variant="code" className="min-w-0 flex-row items-center gap-1 pr-2">
      <pre className="min-w-0 flex-1 overflow-x-auto px-3 py-2.5 font-mono text-xs">{command}</pre>
      <IconButton
        label={copied ? "Copied" : "Copy command"}
        type="button"
        variant="muted"
        size="icon-xs"
        onClick={() => void copy(command)}
      >
        {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
      </IconButton>
    </Card>
  )
}
