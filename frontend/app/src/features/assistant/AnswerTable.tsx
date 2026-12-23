/** Tables in assistant answers: a quiet look, right-aligned numbers and Copy / Add to report. */
import { Check, Copy } from "lucide-react"
import { createContext, useContext, useMemo, useRef, type ComponentProps } from "react"
import {
  Block,
  extractTableDataFromElement,
  tableDataToTSV,
  type BlockProps,
  type ExtraProps,
} from "streamdown"
import { IconButton } from "@/components/icon-button"
import { Surface } from "@/components/ui/surface"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { isEmptyCell, isNumericCell } from "@/lib/numeric-cells"
import { useCopied } from "@/lib/use-copied"
import { cn } from "@/lib/utils"
import { AddToReportMenu } from "./AddToReportMenu"
import { ChatProjectContext } from "./chat-project"

/** The markdown of the block being rendered, which a table slices its own source from. */
const BlockContent = createContext("")

/** Streamdown's `Block`, publishing its `content` so a table can find its source text. */
function AnswerBlock(props: BlockProps) {
  return (
    <BlockContent.Provider value={props.content}>
      <Block {...props} />
    </BlockContent.Provider>
  )
}

/** The table's own markdown. Lines after the first lose the quote or list indent they sit in. */
function tableSource(content: string, node: ExtraProps["node"]): string | null {
  const start = node?.position?.start.offset
  const end = node?.position?.end.offset
  // A report shows raw HTML as source text, so an HTML table has no source to add.
  if (start === undefined || end === undefined || content[start] === "<") return null
  return content
    .slice(start, end)
    .split("\n")
    .map((line, i) => (i === 0 ? line : line.replace(/^[\s>]*/, "")))
    .join("\n")
}

function AnswerTableRoot({ node, children }: ComponentProps<"table"> & ExtraProps) {
  const content = useContext(BlockContent)
  const projectId = useContext(ChatProjectContext)
  const ref = useRef<HTMLDivElement>(null)
  const { copied, copy } = useCopied()
  const source = useMemo(() => tableSource(content, node), [content, node])

  const copyTable = () => {
    const table = ref.current?.querySelector("table")
    if (table) void copy(tableDataToTSV(extractTableDataFromElement(table)), null)
  }

  return (
    <div
      ref={ref}
      className="group/table relative *:data-[slot=table-container]:max-h-96 pointer-coarse:mt-8"
    >
      {/* Hidden, it takes no clicks but stays in the tab order. */}
      <Surface
        variant="actions"
        className={cn(
          "pointer-events-none absolute -top-7 right-0 z-raised opacity-0 transition-opacity",
          "group-hover/table:pointer-events-auto group-hover/table:opacity-100",
          "group-has-focus-visible/table:pointer-events-auto group-has-focus-visible/table:opacity-100",
          "has-aria-expanded:pointer-events-auto has-aria-expanded:opacity-100",
          "pointer-coarse:pointer-events-auto pointer-coarse:opacity-100",
        )}
      >
        <IconButton
          label={copied ? "Copied" : "Copy table"}
          type="button"
          size="icon-xs"
          onClick={copyTable}
        >
          {copied ? <Check className="size-3.5" /> : <Copy className="size-3.5" />}
        </IconButton>
        {projectId && source && (
          <AddToReportMenu projectId={projectId} block={source} size="icon-xs" variant="ghost" />
        )}
      </Surface>
      <Table>{children}</Table>
    </div>
  )
}

function AnswerThead({ children }: ComponentProps<"thead"> & ExtraProps) {
  return <TableHeader>{children}</TableHeader>
}

function AnswerTbody({ children }: ComponentProps<"tbody"> & ExtraProps) {
  return <TableBody>{children}</TableBody>
}

function AnswerTr({ children }: ComponentProps<"tr"> & ExtraProps) {
  return (
    <TableRow variant="ground" className="[thead_&]:hover:bg-transparent">
      {children}
    </TableRow>
  )
}

const EDGES = "first:pl-0 last:pr-0"

/** A cell's text from its hast node, nested elements included. */
function hastText(node: unknown): string {
  const n = node as { type?: string; value?: string; children?: unknown[] } | undefined
  if (!n) return ""
  if (n.type === "text") return n.value ?? ""
  return (n.children ?? []).map(hastText).join("")
}

/** Whether a cell reads as a number or an empty placeholder, judged by its own text. */
function isNumberish(node: ExtraProps["node"]): boolean {
  const text = hastText(node).trim()
  return isNumericCell(text) || (text !== "" && isEmptyCell(text))
}

function AnswerTh({ children, style, colSpan, rowSpan }: ComponentProps<"th"> & ExtraProps) {
  return (
    <TableHead
      style={style}
      colSpan={colSpan}
      rowSpan={rowSpan}
      className={cn(EDGES, "font-medium", style?.textAlign === "right" && "tabular-nums")}
    >
      {children}
    </TableHead>
  )
}

function AnswerTd({ children, style, node, colSpan, rowSpan }: ComponentProps<"td"> & ExtraProps) {
  const right = style?.textAlign === "right"
  return (
    <TableCell
      style={style}
      colSpan={colSpan}
      rowSpan={rowSpan}
      className={cn(
        EDGES,
        "text-panel",
        right && "tabular-nums",
        !isNumberish(node) && "min-w-24 wrap-normal whitespace-normal",
      )}
    >
      {children}
    </TableCell>
  )
}

export { AnswerBlock, AnswerTableRoot, AnswerTbody, AnswerTd, AnswerTh, AnswerThead, AnswerTr }
