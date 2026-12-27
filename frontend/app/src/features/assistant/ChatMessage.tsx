import { Link } from "react-router"
import { format } from "date-fns"
import {
  Check,
  ChevronLeft,
  ChevronRight,
  CircleStop,
  Copy,
  Info,
  RotateCw,
  TriangleAlert,
  Unplug,
} from "lucide-react"
import { memo } from "react"
import { cn } from "@/lib/utils"
import { ModelSettingsHint } from "./ModelSettingsHint"
import { Message, MessageContent } from "./Message"
import { Response } from "./Response"
import { ThinkingLogo } from "./ThinkingLogo"
import { WorkTimeline, type Reveal } from "./WorkTimeline"
import type { Watch } from "./live-work"
import { Button } from "@/components/ui/button"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { hideTrailingRef } from "@/workspace/references/remark-entity-refs"
import { IconButton } from "@/components/icon-button"
import type { CostBlock, MessagePart, TokenUsage } from "@/lib/api/types"
import { compactTokens, parseServerDate } from "@/lib/format"
import { useCopied } from "@/lib/use-copied"
import { TurnCard } from "./TurnCard"
import { useMoney } from "@/lib/stores/auth"
import { settingsPath } from "@/lib/settings-sections"
import { RunChip } from "@/features/runs"
import { ChatChart } from "./ChatChart"
import { ChatTable } from "./ChatTable"
import { CompactionMarker } from "./CompactionMarker"
import { partsText, type TurnView } from "./turn"
import { AnswerCards } from "./AnswerCards"
import { AskCards } from "./AskCards"
import { FeedbackDraftCard } from "./FeedbackDraftCard"

/** The token tooltip's text. Cached tokens only show once any were reused. */
function tokenTooltip(usage: TokenUsage, cost: number | null | undefined, money: Money): string {
  const input = usage.input_tokens ?? 0
  const output = usage.output_tokens ?? 0
  const cacheRead = usage.cache_read_tokens ?? 0
  const cached = cacheRead > 0 ? ` / ${compactTokens(cacheRead)} cached` : ""
  const spent = cost != null ? ` · ${money(cost)}` : ""
  return (
    `${compactTokens(input + output)} tokens ` +
    `(${compactTokens(input)} in / ${compactTokens(output)} out${cached})${spent}`
  )
}

type Money = (micros: number) => string

/** The session's running total, null when neither tokens nor cost are above zero. */
function sessionLine(totals: SessionTotals | undefined, money: Money): string | null {
  if (!totals) return null
  const parts = []
  if (totals.tokens) parts.push(`${compactTokens(totals.tokens)} tokens`)
  if (totals.cost.amount > 0) parts.push(money(totals.cost.amount))
  return parts.length ? `Session: ${parts.join(" · ")}` : null
}

/** The session's totals, which only the last row carries so the others stay memoized. */
export interface SessionTotals {
  tokens: number | null
  cost: CostBlock
}

/** Memoized, so ChatPane must keep `view` and the action callbacks identity-stable for unchanged messages. */
export const ChatMessage = memo(function ChatMessage({
  view,
  canRegenerate,
  onRegenerate,
  canSetVersion,
  onSetVersion,
  versionPending,
  isLast,
  sessionTotals,
  watches,
  lastReply,
  reveal,
  coveredRuns,
}: {
  view: TurnView
  /** An event row's run ids that a turn card above lists, joined by a space. */
  coveredRuns?: string
  /** The monitors this reply armed. */
  watches?: Watch[]
  /** Whether no other reply follows, set on a reply with watches only. */
  lastReply?: boolean
  /** Passed to the reply whose row was asked for. */
  reveal?: Reveal
  /** Passed to the last row only. */
  sessionTotals?: SessionTotals
  /** Offers another reply to the same prompt: the Retry button on a failed or
   * stopped reply, the Regenerate action on a completed one. */
  canRegenerate?: boolean
  onRegenerate?: (id: string) => void
  /** Offers the version arrows, which switch to the version at a 1-based index. */
  canSetVersion?: boolean
  onSetVersion?: (id: string, index: number) => void
  versionPending?: boolean
  isLast?: boolean
}) {
  if (view.role === "event") return <EventMessage view={view} coveredRuns={coveredRuns} />

  if (view.role === "user") {
    const text = partsText(view.parts)
    const answers = view.parts.flatMap((p) => (p.type === "answer" ? [p] : []))
    return (
      <Message from="user" id={view.id}>
        <div className="group relative flex w-full flex-col items-end gap-1">
          {answers.length > 0 && <AnswerCards answers={answers} />}
          {text && <MessageContent>{text}</MessageContent>}
          <TurnActions view={view} isLast={isLast} />
        </div>
      </Message>
    )
  }

  const lastTextIndex = view.parts.reduce((last, p, i) => (p.type === "text" ? i : last), -1)
  // A study step without any call yet shows the timeline last, where its first call will land.
  const firstCall = view.parts.findIndex((p) => p.type === "tool-call")
  const timelineAt = firstCall >= 0 ? firstCall : view.step?.node.title ? view.parts.length : -1
  const thinking = view.status === "streaming" && timelineAt < 0 && view.parts.length === 0
  const content = view.parts.map((part, i) => {
    // Both render as timeline rows.
    if (part.type === "tool-call" || part.type === "branch-report") return null
    return (
      <PartView
        key={i}
        part={part}
        messageId={view.id}
        hideTrailing={view.status === "streaming" && i === lastTextIndex}
      />
    )
  })
  if (timelineAt >= 0) {
    content.splice(
      timelineAt,
      0,
      <WorkTimeline
        key="timeline"
        view={view}
        watches={watches}
        lastReply={lastReply}
        reveal={reveal}
      />,
    )
  }

  return (
    <Message from="assistant" id={view.id}>
      <MessageContent className="group relative flex flex-col gap-2">
        {thinking && <ThinkingLogo />}
        {content}
        <TurnCard
          parts={view.parts}
          turn={{ sessionId: view.sessionId, messageId: view.id }}
          canUndo={isLast === true && view.status !== "streaming"}
        />
        {view.parts.some((p) => p.type === "compaction") && <CompactionMarker />}
        {view.status === "cancelled" && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <CircleStop className="size-3.5 shrink-0" />
            <span className="grow">Stopped</span>
            {canRegenerate && (
              <Button variant="outline" size="sm" onClick={() => onRegenerate?.(view.id)}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        {view.status === "error" && (
          <div className="flex items-center gap-2 text-xs text-destructive">
            <TriangleAlert className="size-3.5 shrink-0" />
            <span className="min-w-0 grow">{view.error ?? "Something went wrong"}</span>
            {view.configError && (
              <ModelSettingsHint
                link="Check model settings"
                ask="Ask an admin to check the assistant's model settings"
                variant="button"
                className="shrink-0"
              />
            )}
            {view.budgetRefusal ? (
              <Button
                variant="link-destructive"
                size="sm"
                className="shrink-0"
                render={<Link to={settingsPath("usage")} />}
              >
                View usage
              </Button>
            ) : (
              canRegenerate && (
                <Button
                  variant="outline"
                  size="sm"
                  className="shrink-0"
                  onClick={() => onRegenerate?.(view.id)}
                >
                  <RotateCw />
                  Retry
                </Button>
              )
            )}
          </div>
        )}
        {view.status === "interrupted" && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <Unplug className="size-3.5 shrink-0" />
            <span className="grow">Interrupted by a server restart</span>
            {canRegenerate && (
              <Button variant="outline" size="sm" onClick={() => onRegenerate?.(view.id)}>
                <RotateCw />
                Retry
              </Button>
            )}
          </div>
        )}
        {(view.status === "complete" || view.status === "cancelled") && (
          <TurnActions
            view={view}
            isLast={isLast}
            sessionTotals={sessionTotals}
            canRegenerate={canRegenerate}
            onRegenerate={onRegenerate}
            canSetVersion={canSetVersion}
            onSetVersion={onSetVersion}
            versionPending={versionPending}
          />
        )}
      </MessageContent>
    </Message>
  )
})

/** A system event, e.g. a settled run resuming the chat.
 * Only the first line renders here, full logs live on the run page. The text
 * line drops whenever any ref part is present, since its chip already covers
 * it. */
function EventMessage({ view, coveredRuns }: { view: TurnView; coveredRuns?: string }) {
  const textPart = view.parts.find((p) => p.type === "text")
  const firstLine = textPart?.text.split("\n")[0] ?? ""
  const runRefs = view.parts.filter((p) => p.type === "run-ref")
  const showText = firstLine && runRefs.length === 0
  const covered = coveredRuns?.split(" ") ?? []

  return (
    <div
      data-testid="event-row"
      className="mx-auto flex w-fit max-w-80p flex-col items-center gap-1.5 py-1 text-xs text-muted-foreground"
    >
      {showText && <span>{firstLine}</span>}
      {runRefs.map(
        (p, i) =>
          !covered.includes(p.run_id) && (
            <RunChip key={`${p.run_id}-${i}`} runId={p.run_id} name={p.name} />
          ),
      )}
    </div>
  )
}

/** Per-turn footer with copy, token counts and time. Always shown on the last
 * turn, revealed on hover or focus for older ones. */
function TurnActions({
  view,
  isLast,
  sessionTotals,
  canRegenerate,
  onRegenerate,
  canSetVersion,
  onSetVersion,
  versionPending,
}: {
  view: TurnView
  isLast?: boolean
  sessionTotals?: SessionTotals
  canRegenerate?: boolean
  onRegenerate?: (id: string) => void
  canSetVersion?: boolean
  onSetVersion?: (id: string, index: number) => void
  versionPending?: boolean
}) {
  const text = partsText(view.parts)
  const { usage } = view
  const money = useMoney()
  const { copied, copy } = useCopied()

  const empty = !text && !usage && !view.createdAt

  if (empty) return null

  return (
    <div
      data-slot="ai-turn-actions"
      className={cn(
        "flex items-center gap-1 text-xs text-muted-foreground",
        isLast
          ? "-mt-1.5"
          : // Older turns reveal their actions over the gap below, so they add no height. The 24px row
            // starts 4px up, which keeps its 16px of icons and text inside the 16px gap. No z-index, so
            // the next turn paints over the row's last 4px and keeps the clicks there.
            cn(
              "pointer-events-none absolute top-full -translate-y-1 opacity-0 transition-opacity group-hover:pointer-events-auto group-hover:opacity-100 group-focus-within:pointer-events-auto group-focus-within:opacity-100",
              view.role === "user" ? "right-0" : "left-0",
            ),
      )}
    >
      {text && (
        <IconButton
          label={copied ? "Copied" : "Copy"}
          type="button"
          variant="muted"
          size="icon-xs"
          onClick={() => void copy(text)}
        >
          {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        </IconButton>
      )}
      {view.status === "complete" && canRegenerate && (
        <IconButton
          label="Regenerate"
          type="button"
          variant="muted"
          size="icon-xs"
          onClick={() => onRegenerate?.(view.id)}
        >
          <RotateCw className="size-3.5" />
        </IconButton>
      )}
      {canSetVersion && view.versionIndex != null && view.versionCount != null && (
        <div className="flex items-center gap-0.5">
          <IconButton
            label="Previous version"
            type="button"
            variant="muted"
            size="icon-xs"
            disabled={versionPending || view.versionIndex <= 1}
            onClick={() => onSetVersion?.(view.id, (view.versionIndex ?? 1) - 1)}
          >
            <ChevronLeft className="size-3.5" />
          </IconButton>
          <span className="text-2xs text-muted-foreground tabular-nums">
            {view.versionIndex}/{view.versionCount}
          </span>
          <IconButton
            label="Next version"
            type="button"
            variant="muted"
            size="icon-xs"
            disabled={versionPending || view.versionIndex >= view.versionCount}
            onClick={() => onSetVersion?.(view.id, (view.versionIndex ?? 0) + 1)}
          >
            <ChevronRight className="size-3.5" />
          </IconButton>
        </div>
      )}
      {usage && isLast && (
        <Tooltip>
          <TooltipTrigger
            render={<span aria-label="Token usage" />}
            className="text-muted-foreground transition-colors hover:text-foreground"
          >
            <Info className="size-3.5" />
          </TooltipTrigger>
          <TooltipContent>
            <div>{tokenTooltip(usage, view.cost, money)}</div>
            {sessionLine(sessionTotals, money) && <div>{sessionLine(sessionTotals, money)}</div>}
          </TooltipContent>
        </Tooltip>
      )}
      {view.createdAt && (
        <Tooltip>
          <TooltipTrigger render={<span className="ml-auto" />}>
            {format(parseServerDate(view.createdAt), "d MMM, HH:mm")}
          </TooltipTrigger>
          <TooltipContent>
            {format(parseServerDate(view.createdAt), "d MMM yyyy, HH:mm")}
          </TooltipContent>
        </Tooltip>
      )}
    </div>
  )
}

/** One part of a reply that is not a timeline row. */
function PartView({
  part,
  messageId,
  hideTrailing,
}: {
  part: Exclude<MessagePart, { type: "tool-call" | "branch-report" }>
  messageId: string
  /** While the turn is still streaming, hides a trailing fragment of the last text part
   * that could still turn into a reference chip once more tokens arrive. */
  hideTrailing?: boolean
}) {
  switch (part.type) {
    case "text":
      return <Response>{hideTrailing ? hideTrailingRef(part.text) : part.text}</Response>
    case "chart":
      return <ChatChart part={part} />
    case "table":
      return <ChatTable part={part} />
    case "change-card":
    case "chart-ref":
    case "document-ref":
    case "layout":
    case "compaction":
      // The turn card and the compaction marker render once per message, not per part.
      return null
    case "ask":
      return (
        <div className="my-2">
          <AskCards messageId={messageId} questions={part.questions} />
        </div>
      )
    case "feedback-draft":
      return <FeedbackDraftCard part={part} />
    case "answer":
      // Only a user row carries one, and its own branch renders it as compact cards.
      return null
    default:
      return null
  }
}
