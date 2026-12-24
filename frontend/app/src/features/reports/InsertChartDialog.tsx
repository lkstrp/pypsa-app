/** The Chart slash item's dialog, to paste a `::chart{...}` directive or ask the assistant. */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Spinner } from "@/components/ui/spinner"
import { Textarea } from "@/components/ui/textarea"
import { requestNewChat } from "@/features/assistant"
import { citeDirective, definitionFromAttrs, directiveProblem } from "@/features/charts"
import { useCreateChart } from "@/lib/api/queries"
import { chartAttrsFromLine } from "./doc/chart-node"

export function InsertChartDialog({
  projectId,
  insert,
  open,
  onOpenChange,
}: {
  projectId: string
  /** Replaces the caller's captured block with a citing chart line. */
  insert: (directive: string) => void
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const [text, setText] = useState("")
  const [error, setError] = useState<string | null>(null)
  const create = useCreateChart(projectId)
  const alert = error ?? create.error?.message

  const finish = (line: string) => {
    insert(line)
    onOpenChange(false)
  }

  const submit = () => {
    const attrs = chartAttrsFromLine(text)
    if (!attrs) {
      setError("not a ::chart{...} directive")
      return
    }
    const problem = directiveProblem(attrs)
    if (problem) {
      setError(`This chart's definition is incomplete: ${problem}`)
      return
    }
    const { definition, frame } = definitionFromAttrs(attrs)
    if (attrs.address) {
      // Without its id, which stays with the line this one was copied from.
      finish(citeDirective(attrs.address, frame))
      return
    }
    // These callbacks are dropped once the dialog unmounts, so a closed one inserts nothing.
    create.mutate(
      { definition: definition!, title: frame.title, caption: frame.caption },
      { onSuccess: (chart) => finish(citeDirective(chart.address, frame)) },
    )
  }

  const askAssistant = () => {
    onOpenChange(false)
    requestNewChat(projectId)
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent size="md">
        <DialogHeader>
          <DialogTitle>Insert chart</DialogTitle>
          <DialogDescription>
            Paste a <code>::chart{"{…}"}</code> directive, or ask the assistant to write one.
          </DialogDescription>
        </DialogHeader>
        <Textarea
          aria-label="Chart directive"
          placeholder='::chart{source="statistics" form="bar" networks="[…]"}'
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setError(null)
            create.reset()
          }}
          className="min-h-28 font-mono text-xs"
        />
        {alert && (
          <p role="alert" className="text-sm text-destructive">
            {alert}
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" onClick={askAssistant}>
            Ask the assistant
          </Button>
          <Button onClick={submit} disabled={create.isPending}>
            {create.isPending && <Spinner />}
            Insert
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
