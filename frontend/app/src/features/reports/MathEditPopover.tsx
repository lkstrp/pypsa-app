/** Edits one formula in a popover, and changes the page markdown only on save. */
import { useEffect, useMemo, useState, useSyncExternalStore, type KeyboardEvent } from "react"
import type { Editor } from "@tiptap/core"
import katex from "katex"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Popover, PopoverContent } from "@/components/ui/popover"
import { Textarea } from "@/components/ui/textarea"
import { cn } from "@/lib/utils"
import {
  BLOCK_MATH,
  INLINE_MATH,
  KATEX_OPTIONS,
  type MathEditStore,
  type MathTarget,
} from "./doc/math-node"

const INLINE_REFUSAL = "Escape `$` as `\\$` inside a formula."
const BLOCK_REFUSAL = "A display formula can't hold a blank line or a `$$` line."
// The table serializer keeps `\|` as written and the table parser reads it back as `|`.
const CELL_REFUSAL =
  "A formula in a table cell can't hold `\\|`; use `\\Vert` or `\\lVert`/`\\rVert`."
// A pipe after an odd run of backslashes; `\\|` survives the table round trip.
const ESCAPED_PIPE = /(?<!\\)(?:\\\\)*\\\|/

function inTableCell(editor: Editor, pos: number): boolean {
  const $pos = editor.state.doc.resolve(pos)
  for (let d = $pos.depth; d > 0; d--) {
    const name = $pos.node(d).type.name
    if (name === "tableCell" || name === "tableHeader") return true
  }
  return false
}

/** The draft as it would be saved, or the reason it would not reload as the same formula. */
function prepare(
  draft: string,
  block: boolean,
  inCell: boolean,
): { latex: string; refusal: string | null } {
  if (block) {
    const latex = draft.replace(/^(?:[ \t]*\n)+/, "").replace(/(?:\n[ \t]*)+$/, "")
    if (!latex.trim()) return { latex: "", refusal: null }
    const src = `$$\n${latex}\n$$`
    return {
      latex,
      refusal: BLOCK_MATH.exec(src)?.[0] === src ? null : BLOCK_REFUSAL,
    }
  }
  const latex = draft.replace(/\r?\n/g, " ").trim()
  if (!latex) return { latex: "", refusal: null }
  const src = `$${latex}$`
  if (INLINE_MATH.exec(src)?.[0] !== src) return { latex, refusal: INLINE_REFUSAL }
  if (inCell && ESCAPED_PIPE.test(latex)) return { latex, refusal: CELL_REFUSAL }
  return { latex, refusal: null }
}

function parseMessage(draft: string, block: boolean): string | null {
  try {
    katex.renderToString(draft, {
      ...KATEX_OPTIONS,
      throwOnError: true,
      displayMode: block,
    })
    return null
  } catch (e) {
    return e instanceof Error ? e.message : String(e)
  }
}

function MathForm({
  editor,
  target,
  store,
}: {
  editor: Editor
  target: MathTarget
  store: MathEditStore
}) {
  const block = target.type === "blockMath"
  const [draft, setDraft] = useState(target.latex)
  const [inCell] = useState(() => inTableCell(editor, target.pos))
  const prepared = useMemo(() => prepare(draft, block, inCell), [draft, block, inCell])
  const message = prepared.refusal ?? parseMessage(draft, block)
  const preview = useMemo(
    () => katex.renderToString(draft, { ...KATEX_OPTIONS, displayMode: block }),
    [draft, block],
  )

  // A document change under the popover discards it. `transaction` also fires for a
  // `setContent` with `emitUpdate: false` (server copy adopted), which `update` misses.
  const [opened] = useState(() => editor.state.doc.nodeAt(target.pos))
  useEffect(() => {
    const check = () => {
      const now = editor.state.doc.nodeAt(target.pos)
      if (!opened || !now || !now.eq(opened)) store.close()
    }
    editor.on("transaction", check)
    return () => void editor.off("transaction", check)
  }, [editor, store, target.pos, opened])

  /** Returns false when the save is refused. */
  function save(): boolean {
    if (prepared.refusal) return false
    store.close()
    const { latex } = prepared
    if (latex === target.latex) return true
    const chain = editor.chain()
    if (!latex) {
      ;(block
        ? chain.deleteBlockMath({ pos: target.pos })
        : chain.deleteInlineMath({ pos: target.pos })
      ).run()
    } else {
      ;(block
        ? chain.updateBlockMath({ pos: target.pos, latex })
        : chain.updateInlineMath({ pos: target.pos, latex })
      ).run()
    }
    return true
  }

  function onKeyDown(e: KeyboardEvent) {
    if (e.key !== "Enter" || e.nativeEvent.isComposing) return
    if (block && !(e.metaKey || e.ctrlKey)) return
    e.preventDefault()
    save()
  }

  const anchor = editor.view.nodeDOM(target.pos)
  const fieldProps = {
    "aria-label": "LaTeX",
    value: draft,
    autoFocus: true,
    onKeyDown,
    className: "font-mono text-xs",
  }

  return (
    <Popover
      open
      onOpenChange={(_next, details) => {
        if (details.reason === "escape-key") store.close()
        else save()
      }}
    >
      <PopoverContent
        className="w-96 gap-2"
        align={block ? "center" : "start"}
        anchor={anchor instanceof Element ? anchor : undefined}
      >
        {block ? (
          <Textarea
            {...fieldProps}
            onChange={(e) => setDraft(e.target.value)}
            className="min-h-24 font-mono text-xs"
          />
        ) : (
          <Input {...fieldProps} onChange={(e) => setDraft(e.target.value)} />
        )}
        <div
          data-testid="math-preview"
          className={cn("max-h-40 overflow-auto", block ? "px-2.5" : "px-3")}
          dangerouslySetInnerHTML={{ __html: preview }}
        />
        {message && (
          <p role="alert" className="text-xs text-destructive">
            {message}
          </p>
        )}
        <div className="flex justify-end">
          <Button size="sm" onClick={save}>
            Done
          </Button>
        </div>
      </PopoverContent>
    </Popover>
  )
}

export function MathEditPopover({ editor }: { editor: Editor }) {
  const store = (editor.storage as unknown as { mathEdit: MathEditStore }).mathEdit
  const target = useSyncExternalStore(
    (fn) => store.subscribe(fn),
    () => store.target,
  )
  if (!target) return null
  return (
    <MathForm key={`${target.type}:${target.pos}`} editor={editor} target={target} store={store} />
  )
}
