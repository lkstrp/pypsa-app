/**
 * The session page's Prompt tab, showing the selected turn's reconstructed
 * model request as plain text, or - once a turn is picked via `DiffPicker` - a
 * unified diff against it.
 */
import { useState } from "react"
import { Button } from "@/components/ui/button"
import { ApiError } from "@/lib/api/client"
import { usePrompt, usePromptDiff, useToolDefinitions, useToolsets, type ToolsetUse } from "@/lib/api/queries"
import { Badge } from "@/components/ui/badge"
import { DiffPicker } from "./DiffPicker"

interface PromptTabProps {
  sessionId: string
  messageId: string | undefined
  /** The selected turn's index, to pick its model calls' tool sets. */
  turnIndex?: number
}

type ToolDefinition = Record<string, unknown>

interface ToolsetChanges {
  added: string[]
  removed: string[]
  rewritten: string[]
}

/** Which tools `after` added, removed or rewrote against `before`, matched by name. */
function diffToolsets(before: ToolDefinition[], after: ToolDefinition[]): ToolsetChanges {
  const byName = (tools: ToolDefinition[]) => new Map(tools.map((tool) => [String(tool.name ?? "?"), JSON.stringify(tool)]))
  const old = byName(before)
  const now = byName(after)
  return {
    added: [...now.keys()].filter((name) => !old.has(name)),
    removed: [...old.keys()].filter((name) => !now.has(name)),
    rewritten: [...now.keys()].filter((name) => old.has(name) && old.get(name) !== now.get(name)),
  }
}

function ToolsetDiff({ before, after }: { before: string; after: string }) {
  const old = useToolDefinitions(before)
  const now = useToolDefinitions(after)
  if (old.error || now.error) {
    return <span className="text-xs text-destructive">{errorMessage(old.error ?? now.error)}</span>
  }
  if (!old.data || !now.data) return null
  const { added, removed, rewritten } = diffToolsets(old.data, now.data)
  return (
    <span aria-label="changes against the call before" className="flex flex-wrap gap-1 font-mono text-xs">
      {added.map((name) => (
        <span key={`+${name}`} className="text-success">
          +{name}
        </span>
      ))}
      {removed.map((name) => (
        <span key={`-${name}`} className="text-destructive">
          −{name}
        </span>
      ))}
      {rewritten.map((name) => (
        <span key={`~${name}`} className="text-warning">
          ~{name}
        </span>
      ))}
    </span>
  )
}

/** One model call's tool set: its hash, what changed against the same agent's call before, and its definitions on demand. */
function ToolsetRow({ use, position }: { use: ToolsetUse; position: number }) {
  const [open, setOpen] = useState(false)
  const definitions = useToolDefinitions(open ? use.hash : undefined)
  return (
    <li className="rounded-md border border-border text-sm">
      <button
        type="button"
        aria-expanded={open}
        disabled={!use.hash}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-2 px-2 py-1 text-left enabled:hover:bg-muted/50"
      >
        <span>Model call {position}</span>
        <span className="font-mono text-xs text-muted-foreground">
          {use.hash ? use.hash.slice(0, 8) : "no tool set"}
        </span>
        {use.changed && <Badge variant="warning">changed</Badge>}
        {use.changed && use.hash && use.previous_hash && <ToolsetDiff before={use.previous_hash} after={use.hash} />}
      </button>
      {open && (
        <div className="border-t border-border p-2 text-xs">
          {definitions.error ? (
            <p className="text-destructive">{errorMessage(definitions.error)}</p>
          ) : !definitions.data ? (
            <p className="text-muted-foreground">Loading tools…</p>
          ) : (
            <ul className="flex flex-col gap-1">
              {definitions.data.map((tool, i) => (
                <li key={i}>
                  <span className="font-mono">{String(tool.name ?? "?")}</span>
                  {typeof tool.description === "string" && (
                    <span className="text-muted-foreground"> · {tool.description}</span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </li>
  )
}

function Toolsets({ sessionId, turnIndex }: { sessionId: string; turnIndex: number | undefined }) {
  const { data, error } = useToolsets(sessionId)
  const uses = (data ?? []).filter((use) => use.turn_index === turnIndex)
  if (!error && uses.length === 0) return null
  return (
    <section aria-label="Tool sets" className="mt-4 flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">Tool sets</h3>
      {error && <p className="text-sm text-destructive">{errorMessage(error)}</p>}
      <ul className="flex flex-col gap-1.5">
        {uses.map((use, i) => (
          <ToolsetRow key={use.span_id} use={use} position={i + 1} />
        ))}
      </ul>
    </section>
  )
}

function DiffLine({ line }: { line: string }) {
  const tint =
    line.startsWith("+") && !line.startsWith("+++")
      ? "text-success"
      : line.startsWith("-") && !line.startsWith("---")
        ? "text-destructive"
        : line.startsWith("@@") || line.startsWith("---") || line.startsWith("+++")
          ? "text-muted-foreground"
          : ""
  // A blank diff line still needs height, hence the non-breaking space.
  return <div className={tint}>{line || " "}</div>
}

/** A query failure's message, generic when it isn't the uniform `ApiError` shape. */
function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong."
}

/** A 409 ("no model request yet"/project-less session) reads fine muted; any
 * other failure (404 unknown turn, 502 app unreachable) needs to stand out. */
function errorClassName(error: unknown): string {
  return error instanceof ApiError && error.status === 409 ? "text-muted-foreground" : "text-destructive"
}

export function PromptTab({ sessionId, messageId, turnIndex }: PromptTabProps) {
  const [pickerOpen, setPickerOpen] = useState(false)
  const [diffRef, setDiffRef] = useState<string | undefined>(undefined)

  const currentRef = messageId ? `${sessionId}/${messageId}` : undefined
  const prompt = usePrompt(sessionId, messageId)
  // `prompt_diff(a, b)` renders `a` as the old side and `b` as the new one, so
  // the picked baseline is `a` and the current turn (what "Diff against…" is
  // diffing against) is `b` - matching the "Back to prompt" affordance's frame.
  const diff = usePromptDiff(diffRef, diffRef ? currentRef : undefined)

  if (!messageId) {
    return <p className="p-4 text-sm text-muted-foreground">Select a turn to see its prompt.</p>
  }

  if (diffRef) {
    return (
      <div className="flex h-full min-h-0 flex-col">
        <div className="flex shrink-0 items-center gap-2 border-b border-border p-2">
          <Button variant="outline" size="sm" onClick={() => setDiffRef(undefined)}>
            Back to prompt
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-4 font-mono text-xs">
          {diff.error ? (
            <p className={errorClassName(diff.error)}>{errorMessage(diff.error)}</p>
          ) : !diff.data ? (
            <p className="text-muted-foreground">Loading diff…</p>
          ) : diff.data.diff === "" ? (
            <p className="text-muted-foreground">prompts are identical</p>
          ) : (
            diff.data.diff.split("\n").map((line, i) => <DiffLine key={i} line={line} />)
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 items-center justify-between border-b border-border p-2">
        <Button variant="outline" size="sm" onClick={() => setPickerOpen(true)}>
          Diff against…
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-4">
        {prompt.error ? (
          <p className={`text-sm ${errorClassName(prompt.error)}`}>{errorMessage(prompt.error)}</p>
        ) : !prompt.data ? (
          <p className="text-sm text-muted-foreground">Loading prompt…</p>
        ) : (
          <pre className="font-mono text-xs whitespace-pre-wrap">{prompt.data.text}</pre>
        )}
        <Toolsets sessionId={sessionId} turnIndex={turnIndex} />
      </div>
      <DiffPicker
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        currentSessionId={sessionId}
        onPick={(ref) => {
          setDiffRef(ref)
          setPickerOpen(false)
        }}
      />
    </div>
  )
}
