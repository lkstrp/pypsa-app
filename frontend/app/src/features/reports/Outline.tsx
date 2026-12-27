/** The report inspector's outline of H2/H3 headings, resynced on `transaction` because `update` skips `emitUpdate: false` doc replacements. */
import { useEffect, useState } from "react"
import type { Editor, EditorEvents } from "@tiptap/core"
import { Skeleton } from "@/components/ui/skeleton"
import { Surface } from "@/components/ui/surface"
import { cn } from "@/lib/utils"

interface OutlineHeading {
  /** The heading node's document position, used as the React key and the jump target. */
  pos: number
  level: 2 | 3
  text: string
}

function collectHeadings(editor: Editor): OutlineHeading[] {
  const headings: OutlineHeading[] = []
  editor.state.doc.descendants((node, pos) => {
    if (node.type.name === "heading" && (node.attrs.level === 2 || node.attrs.level === 3)) {
      headings.push({
        pos,
        level: node.attrs.level as 2 | 3,
        text: node.textContent,
      })
    }
    return true
  })
  return headings
}

export function Outline({
  editor,
  onJump,
}: {
  editor: Editor | undefined
  /** Called after a jump, for a host that covers the document. */
  onJump?: () => void
}) {
  const [headings, setHeadings] = useState<OutlineHeading[]>(() =>
    editor ? collectHeadings(editor) : [],
  )

  useEffect(() => {
    if (!editor) return
    const resync = () => setHeadings(collectHeadings(editor))
    // Caret and selection moves fire `transaction` too, so only doc changes re-walk.
    const onTransaction = ({ transaction }: EditorEvents["transaction"]) => {
      if (transaction.docChanged) resync()
    }
    resync()
    editor.on("transaction", onTransaction)
    return () => {
      editor.off("transaction", onTransaction)
    }
  }, [editor])

  if (!editor) return <Skeleton className="h-4 w-2/3" />
  if (headings.length === 0) return <p className="text-xs text-muted-foreground">No headings</p>

  const jumpTo = (heading: OutlineHeading) => {
    const dom = editor.view.nodeDOM(heading.pos)
    const el = dom instanceof HTMLElement ? dom : (dom?.parentElement ?? null)
    el?.scrollIntoView({ behavior: "smooth", block: "start" })
    editor
      .chain()
      .setTextSelection(heading.pos + 1)
      .run()
    onJump?.()
  }

  return (
    <Surface variant="rail" render={<ul />} className="flex flex-col">
      {headings.map((heading) => (
        <li key={heading.pos}>
          <button
            type="button"
            onClick={() => jumpTo(heading)}
            className={cn(
              "w-full truncate py-0.5 pr-1 text-left text-xs text-muted-foreground hover:text-foreground",
              heading.level === 3 ? "pl-6" : "pl-3",
            )}
          >
            {heading.text || "Untitled"}
          </button>
        </li>
      ))}
    </Surface>
  )
}
