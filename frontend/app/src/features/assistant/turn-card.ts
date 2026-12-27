/** What the turn card lists, and what it says Undo does to it. */
import type { ChangeCardPart, ChartRefPart, DocumentKind, MessagePart } from "@/lib/api/types"
import { addressTab } from "@/workspace"

export type CardTab = ChangeCardPart["tabs"][number]

export interface FileLine {
  path: string
  additions?: number | null
  deletions?: number | null
  /** False for a path only Undo names, which has no counts. */
  listed: boolean
}

/** Null for a document the turn linked without changing. */
type DocumentAction = ChangeCardPart["documents"][number]["action"] | null

export type TurnRow =
  | {
      type: "chart"
      key: string
      part: ChartRefPart
      action: DocumentAction
    }
  | {
      type: "document"
      key: string
      documentId: string
      kind: DocumentKind
      title: string
      action: DocumentAction
    }
  | { type: "tab"; key: string; tab: CardTab }
  | { type: "run"; key: string; runId: string; name: string }
  | { type: "files"; key: string; files: FileLine[] }

export function turnRows(parts: MessagePart[]): TurnRow[] {
  const card = parts.find((p) => p.type === "change-card")
  const actions = new Map(card?.documents.map((d) => [d.document_id, d.action]))
  // A chart replaced in the same turn keeps its address, so its last part stands.
  const charts = new Map<string, TurnRow & { type: "chart" }>()
  for (const part of parts) {
    if (part.type !== "chart-ref" || !addressTab(part.address, part.project_id)) continue
    const key = `chart:${JSON.stringify([part.project_id, part.address])}`
    const action = (part.document_id && actions.get(part.document_id)) || null
    charts.set(key, { type: "chart", key, part, action })
  }

  // A chart document on a board is listed by its figure's row.
  const placed = new Set([...charts.values()].map((c) => c.part.document_id))
  const documents = new Map<string, TurnRow & { type: "document" }>()
  const document = (
    documentId: string,
    kind: DocumentKind,
    title: string,
    action: DocumentAction,
  ) => {
    const key = `${kind}:${documentId}`
    if (!placed.has(documentId) && !documents.has(key))
      documents.set(key, { type: "document", key, documentId, kind, title, action })
  }
  for (const d of card?.documents ?? []) document(d.document_id, d.kind, d.title, d.action)
  for (const p of parts)
    if (p.type === "document-ref") document(p.document_id, p.kind, p.name, null)

  const runIds = new Set(card?.runs.map((r) => r.run_id))
  const tabs: TurnRow[] = (card?.tabs ?? [])
    .filter(
      (tab) =>
        !documents.has(`${tab.kind}:${tab.id}`) && !(tab.kind === "run" && runIds.has(tab.id)),
    )
    .map((tab) => ({ type: "tab", key: `tab:${tab.kind}:${tab.id}`, tab }))

  const runs: TurnRow[] = (card?.runs ?? []).map((r) => ({
    type: "run",
    key: `run:${r.run_id}`,
    runId: r.run_id,
    name: r.name,
  }))

  const listed = (card?.files ?? []).map((f) => ({ ...f, listed: true }))
  // A card settled from a live one never diffed its files, so only the undo names them.
  const undoneFiles = listed.length === 0 ? (card?.undone?.kept_files ?? []) : []
  const keptOnly = undoneFiles.map((path) => ({ path, listed: false }))
  const files: FileLine[] = [...listed, ...keptOnly]

  return [
    ...charts.values(),
    ...documents.values(),
    ...tabs,
    ...runs,
    ...(files.length > 0 ? [{ type: "files" as const, key: "files", files }] : []),
  ]
}

/** What Undo did: the server's record, and the tabs it left alone in this browser. */
export type Undone = NonNullable<ChangeCardPart["undone"]> & {
  /** As `kind:id`. */
  kept_tabs: string[]
}

const isKeptTab = ({ kind, id }: CardTab, undone: Undone) =>
  undone.kept_tabs.includes(`${kind}:${id}`)

function documentOutcome(id: string, action: DocumentAction, undone: Undone): string | null {
  if (!action || undone.kept_documents.includes(id)) return "kept"
  // Undo changes the board row, not the chart on it.
  if (action === "placed") return "taken off"
  if (!undone.deleted_documents.includes(id)) return "restored"
  // Undo deletes only what the turn created, so an edited one was gone before it.
  return action === "created" ? "removed" : null
}

/** Null for a run or an edited document that was deleted before Undo. */
export function rowOutcome(
  row: Exclude<TurnRow, { type: "files" }>,
  undone: Undone,
): string | null {
  switch (row.type) {
    case "chart":
      return documentOutcome(row.part.document_id ?? "", row.action, undone)
    case "document":
      return documentOutcome(row.documentId, row.action, undone)
    case "tab":
      if (isKeptTab(row.tab, undone)) return "kept"
      return row.tab.action === "opened" ? "closed" : "restored"
    case "run":
      if (undone.stopped_runs.includes(row.runId)) return "stopped"
      return undone.kept_runs.includes(row.runId) ? "kept" : null
  }
}

export function fileOutcome(path: string, undone: Undone): "restored" | "kept" {
  return undone.restored_files === 0 || undone.kept_files.includes(path) ? "kept" : "restored"
}

export function filesOutcome(files: FileLine[], undone: Undone): string {
  const kept = files.filter((f) => fileOutcome(f.path, undone) === "kept").length
  if (kept === 0) return "restored"
  if (kept === files.length) return "kept"
  return `${files.length - kept} restored, ${kept} kept`
}

/** `one` for a single thing, a counted plural for more, null for none. */
function counted(n: number, one: string, many: string): string | null {
  if (n === 0) return null
  return n === 1 ? one : `${n} ${many}`
}

const present = (items: (string | null)[]) => items.filter((item) => item !== null)

function listed(items: string[]): string {
  return items.length < 2 ? items.join("") : `${items.slice(0, -1).join(", ")} and ${items.at(-1)}`
}

function sentence(clauses: string[]): string {
  const text = clauses.join(", ")
  return text && `${text.charAt(0).toUpperCase()}${text.slice(1)}.`
}

const DOCUMENT_KINDS: DocumentKind[] = ["report", "map", "chart", "table"]

/** One count per kind of document, `lead` before the noun. */
const countedDocuments = (documents: ChangeCardPart["documents"], lead = "") =>
  DOCUMENT_KINDS.map((kind) =>
    counted(
      documents.filter((d) => d.kind === kind).length,
      `the ${lead}${kind}`,
      `${lead}${kind}s`,
    ),
  )

export function undoSentence(card: ChangeCardPart, activeRunIds: string[]): string {
  const documents = (action: DocumentAction) => card.documents.filter((d) => d.action === action)
  const tabs = (action: CardTab["action"]) => card.tabs.filter((t) => t.action === action).length
  const active = card.runs.filter((r) => activeRunIds.includes(r.run_id)).length

  const restores = present([
    card.restorable ? counted(card.files.length, "1 file", "files") : null,
    ...countedDocuments(documents("edited")),
    counted(tabs("switched"), "the section", "sections"),
  ])
  const deletes = present(countedDocuments(documents("created"), "new "))
  const closes = counted(tabs("opened"), "the tab", "tabs")
  const takesOff = present(countedDocuments(documents("placed")))
  const stops = counted(active, "the run", "runs")
  const does = present([
    restores.length > 0 ? `restores ${listed(restores)}` : null,
    deletes.length > 0 ? `deletes ${listed(deletes)}` : null,
    takesOff.length > 0 ? `takes ${listed(takesOff)} off the board` : null,
    closes && `closes ${closes}`,
    stops && `stops ${stops}`,
  ])
  const keeps = present([
    counted(card.runs.length - active, "the finished run", "finished runs"),
    card.study_steps.length > 0 ? "the study steps" : null,
    !card.restorable && (card.files.length > 0 || card.uncommitted) ? "the file edits" : null,
    card.restorable && card.uncommitted ? "the uncommitted edits" : null,
  ])

  return [sentence(does), sentence(keeps.length > 0 ? [`keeps ${listed(keeps)}`] : [])]
    .filter(Boolean)
    .join(" ")
}

export function undoneSentence(card: ChangeCardPart, undone: Undone): string {
  const tabs = (action: CardTab["action"]) =>
    card.tabs.filter((t) => t.action === action && isKeptTab(t, undone)).length
  // `kept_files` names both paths of a rename, so the card's own files are counted.
  const keptFiles =
    card.files.length > 0
      ? card.files.filter((f) => undone.kept_files.includes(f.path))
      : undone.kept_files
  const stopped = counted(undone.stopped_runs.length, "the run", "runs")
  const kept = present([
    counted(undone.kept_runs.length, "the run", "runs"),
    ...countedDocuments(
      card.documents.filter((d) => undone.kept_documents.includes(d.document_id)),
    ),
    counted(keptFiles.length, "1 file", "files"),
    counted(tabs("opened"), "the tab", "tabs"),
    counted(tabs("switched"), "the section", "sections"),
    undone.study_steps.length > 0 ? "the study steps" : null,
  ])
  return [
    "Turn undone.",
    sentence(stopped ? [`stopped ${stopped}`] : []),
    sentence(kept.length > 0 ? [`kept ${listed(kept)}`] : []),
  ]
    .filter(Boolean)
    .join(" ")
}
