/** The Adjust control of a chart or table, a popover that hands a chat message to `onSend`. */
import { useEffect, useState } from "react"
import { SlidersHorizontal } from "lucide-react"
import { Button } from "@/components/ui/button"
import { IconButton } from "@/components/icon-button"
import { adjustMessage, type AdjustScope, type AdjustTarget } from "./adjust"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Spinner } from "@/components/ui/spinner"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { useUses } from "@/lib/api/queries"
import { CHART_PILL_POPOVER_OFFSET } from "./ChartPill"
import { UsedIn } from "./UsedIn"

const EXAMPLES = {
  chart: [
    "only the winter weeks",
    "group by carrier",
    "show it as a stacked area",
    "leave out the batteries",
  ],
  table: [
    "add a row per country",
    "group by carrier",
    "show capital cost instead",
    "only wind and solar",
  ],
}
const ROTATE_MS = 3000

export function AdjustPrompt({
  projectId,
  sessionId,
  target,
  onSend,
  onOpenSession,
  variant = "button",
}: {
  projectId: string
  /** The chat that asks, whose own uses are not another place. */
  sessionId?: string
  target: AdjustTarget
  /** Gets the finished chat message. */
  onSend: (message: string) => void
  onOpenSession: (sessionId: string) => void
  variant?: "button" | "icon"
}) {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState("")
  const [chosen, setChosen] = useState<AdjustScope | null>(null)
  const [example, setExample] = useState(0)
  const examples = EXAMPLES[target.kind ?? "chart"]
  // Only a chart shown at a place can be changed there alone.
  const scoped = target.kind !== "table" && !!target.place
  const uses = useUses(projectId, target.address, { sessionId, enabled: open && scoped })
  const loading = uses.isFetching
  const failed = !loading && !!uses.error
  const others = uses.data?.filter((use) => use.address !== target.place) ?? []
  const shared = !failed && others.some((use) => !use.pinned)
  const choice = scoped && !loading && (shared || !!target.older)
  const scope = choice ? (chosen ?? (target.older ? "here" : "everywhere")) : "everywhere"

  useEffect(() => {
    if (!open) return
    const timer = setInterval(() => setExample((i) => (i + 1) % examples.length), ROTATE_MS)
    return () => clearInterval(timer)
  }, [open, examples])

  const onOpenChange = (next: boolean) => {
    setOpen(next)
    if (next) setChosen(null)
  }

  const send = () => {
    const wanted = text.trim()
    if (!wanted || loading) return
    onSend(adjustMessage(target, wanted, scope))
    setText("")
    setOpen(false)
  }

  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      {variant === "icon" ? (
        <PopoverTrigger render={<IconButton label="Adjust in chat" type="button" />}>
          <SlidersHorizontal />
        </PopoverTrigger>
      ) : (
        <PopoverTrigger
          render={<Button type="button" variant="outline" size="sm" className="max-md:min-h-11" />}
        >
          <SlidersHorizontal />
          Adjust
        </PopoverTrigger>
      )}
      <PopoverContent
        align="end"
        sideOffset={variant === "icon" ? CHART_PILL_POPOVER_OFFSET : undefined}
        className="w-80"
      >
        <form
          className="flex flex-col gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            send()
          }}
        >
          <div className="flex items-center gap-2">
            <Input
              autoFocus
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={examples[example]}
              aria-label="What to change"
            />
            <Button type="submit" disabled={!text.trim() || loading}>
              Send
            </Button>
          </div>
          {loading && <Spinner />}
          {failed && (
            <p role="alert" className="text-xs text-destructive">
              Could not check where else this chart is used.
              {!target.older && " The change applies everywhere, and the reply names those places."}
            </p>
          )}
          {choice && (
            <>
              {shared && (
                <UsedIn
                  projectId={projectId}
                  uses={others}
                  onOpenSession={onOpenSession}
                  onLeave={() => setOpen(false)}
                />
              )}
              <ToggleGroup
                variant="segmented"
                size="sm"
                aria-label="Where the change applies"
                value={[scope]}
                onValueChange={([next]) => next && setChosen(next as AdjustScope)}
              >
                <ToggleGroupItem value="everywhere">Change everywhere</ToggleGroupItem>
                <ToggleGroupItem value="here">Change only here</ToggleGroupItem>
              </ToggleGroup>
            </>
          )}
        </form>
      </PopoverContent>
    </Popover>
  )
}
