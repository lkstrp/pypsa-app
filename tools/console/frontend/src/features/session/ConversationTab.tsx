/** The session page's Conversation tab, each turn's items in order. */
import { useEffect, useRef, useState, type ReactNode } from "react"
import { Badge } from "@/components/ui/badge"
import type {
  AskCardItem,
  Conversation,
  ConversationItem,
  ConversationTurn,
  ToolCallItem,
  ToolGroupItem,
} from "@/lib/api/queries"
import { formatDuration } from "@/lib/format"
import { renderMarkdown } from "@/lib/markdown"
import { cn } from "@/lib/utils"

interface ConversationTabProps {
  conversation: Conversation
  /** A click on the timeline: scroll to this turn. A new `nonce` repeats the scroll. */
  scrollRequest?: { index: number; nonce: number }
}

function stringify(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value, null, 2)
}

function NotRecorded() {
  return <span className="text-sm text-muted-foreground italic">text not recorded</span>
}

function Block({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <pre className="max-h-64 overflow-auto rounded-md bg-muted p-2 font-mono text-xs whitespace-pre-wrap">
        {children}
      </pre>
    </div>
  )
}

function ToolCallView({ call }: { call: ToolCallItem }) {
  const [open, setOpen] = useState(false)
  const children = call.children ?? []
  const hasDetail =
    call.arguments != null ||
    call.result != null ||
    Boolean(call.error) ||
    children.length > 0
  return (
    <div className="rounded-md border border-border text-sm">
      <button
        type="button"
        aria-expanded={open}
        disabled={!hasDetail}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2 py-1 text-left enabled:hover:bg-muted/50"
      >
        <span
          aria-hidden
          className={cn("size-1.5 shrink-0 rounded-full", call.failed ? "bg-destructive" : "bg-info")}
        />
        <span className="font-mono">{call.name}</span>
        {call.retry && <Badge variant="warning">retry</Badge>}
        {call.failed && <Badge variant="destructive">failed</Badge>}
        <span className="ml-auto shrink-0 text-xs text-muted-foreground">{formatDuration(call.duration_ms)}</span>
      </button>
      {open && (
        <div className="flex flex-col gap-2 border-t border-border p-2">
          {call.arguments !== undefined && call.arguments !== null && (
            <Block label="Arguments">{stringify(call.arguments)}</Block>
          )}
          {call.result !== undefined && call.result !== null && <Block label="Result">{stringify(call.result)}</Block>}
          {call.error && <p className="font-mono text-xs text-destructive">{call.error}</p>}
          {children.length > 0 && (
            <div className="flex flex-col gap-2 border-l-2 border-border pl-3">
              {children.map((child, i) => (
                <ItemView key={i} item={child} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function ToolGroupView({ group }: { group: ToolGroupItem }) {
  const [open, setOpen] = useState(false)
  return (
    <div className="rounded-md border border-border text-sm">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2 py-1 text-left hover:bg-muted/50"
      >
        <span
          aria-hidden
          className={cn("size-1.5 shrink-0 rounded-full", group.errors > 0 ? "bg-destructive" : "bg-info")}
        />
        <span className="font-mono">{group.name}</span>
        <Badge variant="outline">×{group.count}</Badge>
        {group.errors > 0 && <Badge variant="destructive">{group.errors} failed</Badge>}
        <span className="ml-auto shrink-0 text-xs text-muted-foreground">{formatDuration(group.total_ms)}</span>
      </button>
      {open && (
        <div className="flex flex-col gap-2 border-t border-border p-2">
          {group.calls.map((call, i) => (
            <ToolCallView key={call.call_id || i} call={call} />
          ))}
        </div>
      )}
    </div>
  )
}

function AskCardView({ card }: { card: AskCardItem }) {
  return (
    <div className="flex max-w-xl flex-col gap-3 rounded-md border border-border p-3 text-sm">
      {card.questions.map((question) => {
        const answer = question.answer
        const chosen = new Set(answer?.values ?? [])
        return (
          <div key={question.id} className="flex flex-col gap-1.5">
            <span className="text-xs text-muted-foreground">Ask card · {question.key}</span>
            <span>{question.prompt}</span>
            <ul className="flex flex-col items-start gap-1">
              {question.options.map((option) => (
                <li key={option.value} className="flex flex-wrap items-center gap-1.5">
                  <Badge
                    size="lg"
                    variant={chosen.has(option.value) ? "default" : "outline"}
                    data-chosen={chosen.has(option.value) ? "" : undefined}
                  >
                    {option.label}
                  </Badge>
                  {question.default === option.value && <Badge variant="muted">default</Badge>}
                  {option.detail && <span className="text-xs text-muted-foreground">{option.detail}</span>}
                </li>
              ))}
            </ul>
            {answer?.unanswered && <Badge variant="warning">unanswered</Badge>}
            {answer?.other_text && (
              <p className="text-xs">
                <span className="text-muted-foreground">Other: </span>
                {answer.other_text}
              </p>
            )}
            {!answer && <span className="text-xs text-muted-foreground">no answer</span>}
          </div>
        )
      })}
    </div>
  )
}

function CardRow({ chip, title, detail }: { chip: string; title: string; detail?: string }) {
  return (
    <div className="flex max-w-xl items-center gap-2 rounded-md border border-border px-3 py-2 text-sm">
      <Badge variant="outline">{chip}</Badge>
      <span className="min-w-0 truncate">{title}</span>
      {detail && <span className="ml-auto shrink-0 text-xs text-muted-foreground">{detail}</span>}
    </div>
  )
}

function ChartCardView({ item }: { item: Extract<ConversationItem, { type: "chart_card" }> }) {
  return (
    <div className="flex max-w-xl flex-col gap-2 rounded-md border border-border p-3 text-sm">
      <div className="flex items-center gap-2">
        <Badge variant="outline">chart</Badge>
        <span className="font-medium">{item.title}</span>
        <span className="ml-auto text-xs text-muted-foreground">{item.form}</span>
      </div>
      {item.columns.length > 0 && (
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              {item.columns.map((c) => (
                <th key={c} className="pr-2 font-medium">
                  {c}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {item.rows.map((row, i) => (
              <tr key={i}>
                {item.columns.map((c, j) => (
                  <td key={c} className="pr-2 font-mono">
                    {String(row[j] ?? "")}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {item.total > item.rows.length && (
        <span className="text-xs text-muted-foreground">
          {item.rows.length} of {item.total} rows
        </span>
      )}
    </div>
  )
}

function ItemView({ item }: { item: ConversationItem }) {
  switch (item.type) {
    case "user_text":
      return (
        <div className="flex justify-end">
          <div className="max-w-[80%] rounded-lg bg-muted px-3 py-2 text-sm whitespace-pre-wrap">
            {item.text ?? <NotRecorded />}
          </div>
        </div>
      )
    case "assistant_text":
      return <div className="max-w-[80%] text-sm">{item.text === null ? <NotRecorded /> : renderMarkdown(item.text)}</div>
    case "tool_call":
      return <ToolCallView call={item} />
    case "tool_group":
      return <ToolGroupView group={item} />
    case "ask_card":
      return <AskCardView card={item} />
    case "event":
      return (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <Badge variant="muted">event</Badge>
          {item.text ?? <NotRecorded />}
        </div>
      )
    case "chart_card":
      return <ChartCardView item={item} />
    case "report_ref":
      return <CardRow chip="report" title={item.name ?? item.report_id} />
    case "run_ref":
      return <CardRow chip="run" title={item.name ?? item.run_id} />
    case "turn_failure":
      return (
        <div role="alert" className="max-w-xl rounded-md bg-destructive/10 px-3 py-2 text-sm text-destructive">
          {item.kind === "budget" ? "Turn stopped: budget reached" : "Turn failed"}
          {item.message ? `: ${item.message}` : ""}
        </div>
      )
  }
}

function TurnView({ turn }: { turn: ConversationTurn }) {
  return (
    <section data-turn-index={turn.index} aria-label={`Turn ${turn.index + 1}`} className="flex flex-col gap-2">
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <span>Turn {turn.index + 1}</span>
        {turn.prompt_kind && <span>· {turn.prompt_kind}</span>}
        {turn.model && <span className="font-mono">· {turn.model}</span>}
        {turn.failed && <Badge variant="destructive">failed</Badge>}
        <span className="ml-auto">{formatDuration(turn.duration_ms)}</span>
      </div>
      {turn.items.map((item, i) => (
        <ItemView key={i} item={item} />
      ))}
    </section>
  )
}

export function ConversationTab({ conversation, scrollRequest }: ConversationTabProps) {
  const root = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!scrollRequest) return
    const target = root.current?.querySelector(`[data-turn-index="${scrollRequest.index}"]`)
    // jsdom has no layout, so `scrollIntoView` is optional there.
    if (target instanceof HTMLElement) target.scrollIntoView?.({ block: "start", behavior: "smooth" })
  }, [scrollRequest])

  return (
    <div ref={root} className="flex h-full min-h-0 flex-col gap-4 overflow-auto p-4">
      {conversation.level === "metadata" && (
        <p role="note" className="rounded-md border border-border bg-muted/50 px-3 py-2 text-xs text-muted-foreground">
          This session was recorded at metadata level: message text, tool arguments and results were not stored.
        </p>
      )}
      {conversation.turns.length === 0 ? (
        <p className="text-sm text-muted-foreground">No turns yet.</p>
      ) : (
        conversation.turns.map((turn) => <TurnView key={turn.index} turn={turn} />)
      )}
    </div>
  )
}
