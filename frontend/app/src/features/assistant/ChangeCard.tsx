import { useContext, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { FileDiff, Undo2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import { Surface } from "@/components/ui/surface"
import { RunStatusDot } from "@/components/run-status"
import { EmbedCard } from "@/components/embed-card"
import { useProject, useResolvedRun } from "@/lib/api/queries"
import type { ChangeCardPart } from "@/lib/api/types"
import { canEdit } from "@/lib/roles"
import { openTab, tabHref, type TurnRef } from "@/workspace"
import { ChatProjectContext } from "./chat-project"
import { undoTurn } from "./undo-turn"

/** At most this many file rows show, the rest fold into a "+N more" line. */
const MAX_ROWS = 5

function Count({ sign, value, tone }: { sign: "+" | "-"; value: number; tone: string }) {
  return (
    <span className={value === 0 ? "text-muted-foreground" : tone}>
      {sign}
      {value}
    </span>
  )
}

const ROW = "flex items-center gap-2 px-2.5 py-1"

/** Study steps arrive as the tool that took them. */
const STUDY_STEP_LABELS: Record<string, string> = {
  settle_spec: "Settled a spec",
  drop_spec: "Dropped a spec",
  write_bundle: "Wrote the bundle",
  submit_bundle: "Submitted the bundle",
  close_study: "Closed the study",
}

function studyStepsText(steps: string[]): string {
  const labels = steps.map((step) => {
    const known = STUDY_STEP_LABELS[step]
    if (known) return known
    const words = step.replaceAll("_", " ")
    return words.charAt(0).toUpperCase() + words.slice(1)
  })
  return [...new Set(labels)].join(", ")
}

function headerOf(part: ChangeCardPart): string {
  if (part.undone) return "Turn undone"
  return part.live ? "This turn so far" : "This turn changed"
}

function RunRow({ id, name, outcome }: { id: string; name: string; outcome: string | null }) {
  const { status, unavailable } = useResolvedRun(id, null, { throwOnError: false })
  return (
    <div className={ROW}>
      <span className="min-w-0 grow truncate">{name}</span>
      {status && <RunStatusDot status={status} />}
      {outcome ? (
        <span className="shrink-0 text-muted-foreground">{outcome}</span>
      ) : (
        unavailable && <span className="shrink-0 text-muted-foreground">unavailable</span>
      )}
    </div>
  )
}

function DocumentRow({
  id,
  kind,
  title,
  deleted,
  kept,
  projectId,
}: {
  id: string
  kind: ChangeCardPart["documents"][number]["kind"]
  title: string
  deleted: boolean
  /** Saved after the turn, so the undo left it as it is. */
  kept: boolean
  projectId: string | null
}) {
  return (
    <div className={ROW}>
      {deleted || !projectId || kind !== "report" ? (
        <span className="min-w-0 grow truncate">{title}</span>
      ) : (
        <span className="flex min-w-0 grow">
          <Surface
            variant="reference"
            className="min-w-0 truncate px-1 font-medium"
            render={
              <a
                href={tabHref({ kind: "report", reportId: id, projectId })}
                onClick={(event) => {
                  event.preventDefault()
                  openTab({ kind: "report", reportId: id, projectId })
                }}
              />
            }
          >
            {title}
          </Surface>
        </span>
      )}
      {deleted && <span className="shrink-0 text-muted-foreground">deleted</span>}
      {kept && <span className="shrink-0 text-muted-foreground">kept</span>}
    </div>
  )
}

/**
 * The turn's summary of what it changed: surfaces opened, runs, documents, workflow files and
 * the study steps. Undo is offered by the caller, only on the last settled reply.
 */
export function ChangeCard({
  part,
  turn,
  canUndo = false,
}: {
  part: ChangeCardPart
  turn?: TurnRef
  canUndo?: boolean
}) {
  const qc = useQueryClient()
  const projectId = useContext(ChatProjectContext)
  const { data: project } = useProject(projectId ?? undefined, {
    throwOnError: false,
  })
  const [pending, setPending] = useState(false)

  const empty =
    part.files.length === 0 &&
    part.opened.length === 0 &&
    part.switched === 0 &&
    part.runs.length === 0 &&
    part.documents.length === 0 &&
    part.study_steps.length === 0
  if (empty) return null

  const shown = part.files.slice(0, MAX_ROWS)
  const extra = part.files.length - shown.length
  const undone = part.undone
  const restored = (undone?.restored_files ?? 0) > 0
  // A card settled from a live one never diffed its files, so undo names them.
  const keptOnly = (undone?.kept_files ?? []).filter(
    (path) => !part.files.some((f) => f.path === path),
  )
  const editable = !project || canEdit(project.effective_role)
  const showUndo = canUndo && part.undoable && !undone && editable && turn !== undefined

  return (
    <EmbedCard data-testid="change-card" className="flex w-full flex-col text-xs">
      <div
        data-testid="change-card-header"
        className="flex items-center gap-1.75 px-2.5 py-1.75 font-semibold"
      >
        <FileDiff className="size-3.5 shrink-0" />
        <span className="grow">{headerOf(part)}</span>
        {showUndo && (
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
        )}
      </div>
      <Separator />
      <div className="flex flex-col py-1">
        {part.opened.map((o) => (
          <div key={o.slot} className={ROW}>
            Opened {o.count} {o.count === 1 ? "tab" : "tabs"} in {o.slot}
          </div>
        ))}
        {part.switched > 0 && (
          <div className={ROW}>
            Switched {part.switched} {part.switched === 1 ? "section" : "sections"}
          </div>
        )}
        {part.runs.map((r) => (
          <RunRow
            key={r.run_id}
            id={r.run_id}
            name={r.name}
            outcome={
              undone?.stopped_runs.includes(r.run_id)
                ? "stopped"
                : undone?.kept_runs.includes(r.run_id)
                  ? "kept"
                  : null
            }
          />
        ))}
        {part.documents.map((d) => (
          <DocumentRow
            key={d.document_id}
            id={d.document_id}
            kind={d.kind}
            title={d.title}
            deleted={!!undone?.deleted_documents.includes(d.document_id)}
            kept={!!undone?.kept_documents.includes(d.document_id)}
            projectId={projectId}
          />
        ))}
        {shown.map((f) => (
          <div key={f.path} className={ROW}>
            <span className="min-w-0 grow truncate font-mono text-muted-foreground">{f.path}</span>
            {undone?.kept_files.includes(f.path) ? (
              <span className="shrink-0 text-muted-foreground">kept</span>
            ) : restored ? (
              <span className="shrink-0 text-muted-foreground">
                <span className="tabular-nums">
                  +{f.additions ?? 0} -{f.deletions ?? 0}
                </span>{" "}
                restored
              </span>
            ) : (
              <span className="shrink-0 tabular-nums">
                <Count sign="+" value={f.additions ?? 0} tone="text-success" />{" "}
                <Count sign="-" value={f.deletions ?? 0} tone="text-destructive" />
              </span>
            )}
          </div>
        ))}
        {extra > 0 && <div className="px-2.5 py-1 text-muted-foreground">+{extra} more</div>}
        {keptOnly.map((path) => (
          <div key={path} className={ROW}>
            <span className="min-w-0 grow truncate font-mono text-muted-foreground">{path}</span>
            <span className="shrink-0 text-muted-foreground">kept</span>
          </div>
        ))}
        {part.study_steps.length > 0 && (
          <div className="px-2.5 py-1 text-muted-foreground">
            {undone ? "Study steps kept" : "Undo keeps the study steps"}:{" "}
            {studyStepsText(part.study_steps)}
          </div>
        )}
      </div>
    </EmbedCard>
  )
}
