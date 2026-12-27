import {
  Fragment,
  useContext,
  useEffect,
  useState,
  type ComponentType,
  type MouseEvent,
  type ReactNode,
} from "react"
import { useQueryClient } from "@tanstack/react-query"
import { ArrowUpRight, BarChart3, ChevronDown, FileDiff, TriangleAlert, Undo2 } from "lucide-react"
import { Link, type LinkProps } from "react-router"
import { Button } from "@/components/ui/button"
import { Card } from "@/components/ui/card"
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible"
import { Item } from "@/components/ui/item"
import { Separator } from "@/components/ui/separator"
import { RunStatusBadge } from "@/components/run-status"
import { EmbedCard } from "@/components/embed-card"
import { isNotFound } from "@/lib/api/errors"
import {
  isTerminalRun,
  useActiveRunSummaries,
  useDocument,
  useProject,
  useResolvedRun,
  useResolvedRunStates,
  useUnavailableDocumentIds,
  useUnavailableRunIds,
} from "@/lib/api/queries"
import type { ChangeCardPart, ChartRefPart, MessagePart } from "@/lib/api/types"
import { humanize } from "@/lib/format"
import { canEdit } from "@/lib/roles"
import { cn } from "@/lib/utils"
import {
  addressTab,
  descriptorOf,
  highlightTab,
  KINDS,
  kindOf,
  openItemTab,
  openTab,
  rendererOf,
  reveal,
  tabHref,
  tabKey,
  useKeptTabs,
  type TabDescriptor,
  type TurnRef,
} from "@/workspace"
import { ChatProjectContext } from "./chat-project"
import {
  fileOutcome,
  filesOutcome,
  rowOutcome,
  turnRows,
  undoneSentence,
  undoSentence,
  type CardTab,
  type FileLine,
  type TurnRow,
  type Undone,
} from "./turn-card"
import { undoTurn } from "./undo-turn"

/** Runs `open` on a plain click, a modifier click stays with the browser. */
const onPlainClick = (open: () => boolean) => (e: MouseEvent) => {
  const plain = e.button === 0 && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
  if (plain && open()) e.preventDefault()
}

const tabLink = (desc: TabDescriptor): LinkProps => ({
  to: tabHref(desc),
  onClick: onPlainClick(() => {
    if (rendererOf(desc.kind)?.opensBeside) openItemTab(desc)
    else openTab(desc)
    return true
  }),
})

function Row({
  icon: Icon,
  kind,
  name,
  status,
  word,
  outcome,
  muted = !!outcome,
  link,
}: {
  icon?: ComponentType<{ className?: string }>
  kind: string
  name?: string
  status?: ReactNode
  /** What the turn did, or why the row cannot be opened. */
  word?: string | null
  /** What Undo did, in place of the word and the arrow. */
  outcome?: string | null
  /** Set on every name of an undone card, with or without an outcome. */
  muted?: boolean
  link?: LinkProps
}) {
  return (
    <Item
      data-testid="turn-row"
      size="xs"
      className="flex-nowrap text-xs"
      render={link && <Link {...link} />}
    >
      {Icon && <Icon className="size-3.5 shrink-0 text-muted-foreground" />}
      {name?.toLowerCase() !== kind.toLowerCase() && (
        <span className="shrink-0 text-muted-foreground">{kind}</span>
      )}
      <span
        className={cn(
          "min-w-0 flex-1 truncate",
          muted ? "font-medium text-muted-foreground" : "font-semibold",
        )}
      >
        {name}
      </span>
      {status}
      {(outcome ?? word) && (
        <span className="shrink-0 text-muted-foreground">{outcome ?? word}</span>
      )}
      {link && !outcome && <ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground" />}
    </Item>
  )
}

function ChartRow({
  part,
  action,
  outcome,
  muted,
}: {
  part: ChartRefPart
  action: string | null
  outcome: string | null
  muted: boolean
}) {
  useEffect(() => () => highlightTab(null), [])
  const tab = addressTab(part.address, part.project_id)
  if (!tab) return null
  const { desc, section, fields } = tab
  const key = tabKey(desc)
  const removed = outcome === "removed" || outcome === "taken off"
  const label = kindOf(desc).sections.find((s) => s.id === section)?.label ?? section
  return (
    <Row
      icon={BarChart3}
      kind="Chart"
      name={part.title}
      word={action}
      outcome={outcome}
      muted={muted}
      status={!removed && <span className="sr-only">Open in {label}</span>}
      link={
        removed
          ? undefined
          : {
              to: tabHref(desc, fields),
              onClick: onPlainClick(() => reveal(part.address, part.project_id)),
              onPointerEnter: () => highlightTab(key),
              onPointerLeave: () => highlightTab(null),
              onFocus: () => highlightTab(key),
              onBlur: () => highlightTab(null),
            }
      }
    />
  )
}

function DocumentRow({
  row,
  outcome,
  muted,
}: {
  row: TurnRow & { type: "document" }
  outcome: string | null
  muted: boolean
}) {
  const projectId = useContext(ChatProjectContext)
  const removed = outcome === "removed"
  // A document Undo removed is known to be gone.
  const document = useDocument(projectId ?? undefined, removed ? undefined : row.documentId, {
    throwOnError: false,
  })
  const unavailable = isNotFound(document.error)
  const desc = projectId ? descriptorOf(row.kind, row.documentId, projectId) : null
  return (
    <Row
      icon={rendererOf(row.kind)?.Icon ?? BarChart3}
      kind={humanize(row.kind)}
      name={row.title}
      word={unavailable ? "unavailable" : row.action}
      // Undo skips a document that is gone, so it restored none.
      outcome={unavailable && outcome === "restored" ? null : outcome}
      muted={muted}
      link={desc && !removed && !unavailable ? tabLink(desc) : undefined}
    />
  )
}

/** A tab whose name the renderer of its kind resolves. */
function NamedTabRow({
  tab,
  desc,
  outcome,
}: {
  tab: CardTab
  desc: TabDescriptor
  outcome: string | null
}) {
  const renderer = rendererOf(tab.kind)
  const name = kindOf(desc).useName(desc as never)
  const kind = humanize(tab.kind)
  // Some renderers lead their name with the kind, which the row already says.
  const lead = `${kind} · `
  return (
    <Row
      icon={renderer?.Icon}
      kind={kind}
      name={name?.startsWith(lead) ? name.slice(lead.length) : name}
      word={tab.action}
      outcome={outcome}
      link={name ? tabLink(desc) : undefined}
    />
  )
}

function TabRow({ tab, outcome }: { tab: CardTab; outcome: string | null }) {
  const projectId = useContext(ChatProjectContext)
  const desc = projectId ? descriptorOf(tab.kind, tab.id, projectId) : null
  if (desc) return <NamedTabRow tab={tab} desc={desc} outcome={outcome} />
  return (
    <Row
      icon={rendererOf(tab.kind)?.Icon}
      kind={humanize(tab.kind)}
      word={tab.action}
      outcome={outcome}
    />
  )
}

function RunRow({
  id,
  name,
  outcome,
  muted,
}: {
  id: string
  name: string
  outcome: string | null
  muted: boolean
}) {
  const chatProject = useContext(ChatProjectContext)
  const run = useResolvedRun(id, null, { throwOnError: false })
  const projectId = run.projectId ?? chatProject
  return (
    <Row
      icon={KINDS.run.Icon}
      kind="Run"
      name={name}
      status={
        run.status && <RunStatusBadge size="sm" status={run.status} cancelling={run.cancelling} />
      }
      word={run.unavailable ? "unavailable" : null}
      outcome={outcome}
      muted={muted}
      link={
        projectId && !run.unavailable ? tabLink({ kind: "run", runId: id, projectId }) : undefined
      }
    />
  )
}

function Count({ sign, value, tone }: { sign: "+" | "-"; value: number; tone: string }) {
  return (
    <span className={value === 0 ? "text-muted-foreground" : tone}>
      {sign}
      {value}
    </span>
  )
}

function Counts({ additions, deletions }: { additions: number; deletions: number }) {
  return (
    <span className="shrink-0 tabular-nums">
      <Count sign="+" value={additions} tone="text-success" />{" "}
      <Count sign="-" value={deletions} tone="text-destructive" />
    </span>
  )
}

function FilesRow({ files, undone }: { files: FileLine[]; undone?: Undone | null }) {
  const total = (side: "additions" | "deletions") =>
    files.reduce((sum, f) => sum + (f[side] ?? 0), 0)
  return (
    <Collapsible>
      <CollapsibleTrigger
        render={
          <Item
            data-testid="turn-row"
            variant="option"
            size="xs"
            className="flex-nowrap px-2.5 py-2 text-left text-xs"
            render={<button type="button" />}
          />
        }
      >
        <FileDiff className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="shrink-0 text-muted-foreground">Files</span>
        <span
          className={cn(
            "min-w-0 flex-1 truncate",
            undone ? "font-medium text-muted-foreground" : "font-semibold",
          )}
        >
          {files.length} changed
        </span>
        {undone ? (
          <span className="shrink-0 text-muted-foreground">{filesOutcome(files, undone)}</span>
        ) : (
          <Counts additions={total("additions")} deletions={total("deletions")} />
        )}
        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground transition-transform group-data-panel-open/item:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent>
        <div className="flex flex-col pb-1.5">
          {files.map((f) => (
            <div key={f.path} className="flex items-center gap-2 py-0.5 pr-2.5 pl-8">
              <span className="min-w-0 flex-1 truncate font-mono text-muted-foreground">
                {f.path}
              </span>
              {f.listed && <Counts additions={f.additions ?? 0} deletions={f.deletions ?? 0} />}
              {undone && (
                <span className="shrink-0 text-muted-foreground">
                  {fileOutcome(f.path, undone)}
                </span>
              )}
            </div>
          ))}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

function RowOf({ row, undone }: { row: TurnRow; undone?: Undone | null }) {
  if (row.type === "files") return <FilesRow files={row.files} undone={undone} />
  const outcome = undone ? rowOutcome(row, undone) : null
  switch (row.type) {
    case "chart":
      return <ChartRow part={row.part} action={row.action} outcome={outcome} muted={!!undone} />
    case "document":
      return <DocumentRow row={row} outcome={outcome} muted={!!undone} />
    case "tab":
      return <TabRow tab={row.tab} outcome={outcome} />
    case "run":
      return <RunRow id={row.runId} name={row.name} outcome={outcome} muted={!!undone} />
  }
}

/** Which file the project's history refuses, and with it the turn's edits. */
function UncommittedRow({ reason }: { reason: string }) {
  return (
    <Item size="xs" className="flex-nowrap items-start text-xs">
      <TriangleAlert className="mt-0.5 size-3.5 shrink-0 text-warning" />
      <div className="min-w-0 flex-1">
        <div className="font-semibold">File edits not committed</div>
        <div className="wrap-anywhere text-muted-foreground">{reason}</div>
      </div>
    </Item>
  )
}

/** The runs Undo would still stop, counting any unread run while the run list loads. */
function useActiveRunIds(runIds: string[]): string[] {
  const states = useResolvedRunStates(runIds, { throwOnError: false })
  const list = useActiveRunSummaries({ throwOnError: false, enabled: runIds.length > 0 })
  return runIds.filter((id) =>
    states[id] ? !isTerminalRun(states[id].status) : list === undefined,
  )
}

function UndoFooter({ card, turn }: { card: ChangeCardPart; turn: TurnRef }) {
  const qc = useQueryClient()
  const projectId = useContext(ChatProjectContext)
  const { data: project } = useProject(projectId ?? undefined, { throwOnError: false })
  const [pending, setPending] = useState(false)
  const runIds = card.runs.map((r) => r.run_id)
  const activeRunIds = useActiveRunIds(runIds)
  const goneRuns = useUnavailableRunIds(runIds, { throwOnError: false })
  const goneDocuments = useUnavailableDocumentIds(
    projectId ?? undefined,
    card.documents.map((d) => d.document_id),
    { throwOnError: false },
  )
  // Undo skips a document or run that is gone.
  const documents = card.documents.filter((d) => !goneDocuments.includes(d.document_id))
  const runs = card.runs.filter((r) => !goneRuns.includes(r.run_id))
  if (project && !canEdit(project.effective_role)) return null
  return (
    <Card variant="footer" data-testid="turn-footer">
      <Button
        variant="outline"
        size="xs"
        disabled={pending}
        onClick={() => {
          setPending(true)
          void undoTurn(qc, turn).finally(() => setPending(false))
        }}
      >
        <Undo2 />
        Undo turn
      </Button>
      <span className="min-w-0 flex-1 text-muted-foreground">
        {undoSentence({ ...card, documents, runs }, activeRunIds)}
      </span>
    </Card>
  )
}

/** Everything one turn made or changed, a row each. */
export function TurnCard({
  parts,
  turn,
  canUndo = false,
}: {
  parts: MessagePart[]
  turn?: TurnRef
  /** Only the last settled reply offers Undo. */
  canUndo?: boolean
}) {
  const rows = turnRows(parts)
  const card = parts.find((p) => p.type === "change-card")
  const projectId = useContext(ChatProjectContext)
  // A tab a document or run row stands for is left out.
  const tabs = rows.flatMap((r) => (r.type === "tab" ? [r.tab] : []))
  const kept_tabs = useKeptTabs(card?.undone ? turn : undefined, tabs, projectId ?? null)
  const uncommitted = card?.uncommitted
  if (rows.length === 0 && !uncommitted) return null
  const undone = card?.undone && { ...card.undone, kept_tabs }
  let footer: ReactNode = null
  if (card && undone) {
    footer = (
      <Card variant="footer" data-testid="turn-footer">
        <Undo2 className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="min-w-0 flex-1 text-muted-foreground">{undoneSentence(card, undone)}</span>
      </Card>
    )
  } else if (card && canUndo && card.undoable && !card.live && turn) {
    footer = <UndoFooter card={card} turn={turn} />
  }
  return (
    <EmbedCard data-testid="turn-card" className="my-2 flex w-full flex-col text-xs">
      {rows.map((row, i) => (
        <Fragment key={row.key}>
          {i > 0 && <Separator />}
          <RowOf row={row} undone={undone} />
        </Fragment>
      ))}
      {uncommitted && (
        <>
          {rows.length > 0 && <Separator />}
          <UncommittedRow reason={uncommitted} />
        </>
      )}
      {footer}
    </EmbedCard>
  )
}
