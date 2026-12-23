import { code } from "@streamdown/code"
import type { Root } from "mdast"
import { useContext, useEffect, useMemo, useRef, type ReactNode } from "react"
import { defaultRemarkPlugins, Streamdown, type ExtraProps } from "streamdown"
import { visit } from "unist-util-visit"
import { fileImageSrc } from "@/lib/api/project-files"
import { cn } from "@/lib/utils"
import { ReferenceChip } from "@/workspace/references/ReferenceChip"
import { isRefKind } from "@/workspace/references/kinds"
import { remarkEntityRefs } from "@/workspace/references/remark-entity-refs"
import {
  AnswerBlock,
  AnswerTableRoot,
  AnswerTbody,
  AnswerTd,
  AnswerTh,
  AnswerThead,
  AnswerTr,
} from "./AnswerTable"
import { ChatProjectContext } from "./chat-project"
import { remarkNumericColumns } from "./remark-numeric-columns"

// Shiki lives behind streamdown's code plugin since v2. Its default pair is
// [github-light, github-dark] and every token carries both colors, so the
// `dark:` variant on `.dark` picks the right one without a theme prop here.
const plugins = { code }

// Chat has no download control, and `AnswerTable` draws its own table actions.
const controls = {
  code: { download: false },
  table: { copy: false, download: false, fullscreen: false },
}

// Replaces, not merges, streamdown's own remark pipeline (gfm + its code-meta
// plugin) so `remarkEntityRefs` still turns `:run{…}` / `:network{…}` /
// `:report{…}` directives into `entityRef` nodes on top of it.
const remarkPlugins = [
  ...Object.values(defaultRemarkPlugins),
  remarkEntityRefs,
  remarkNumericColumns,
]

/** Points an image written as a workdir path, `![caption](figures/x.png)`, at that file of
 * the chat's project, as a report does. Left as written, streamdown's URL check finds no
 * address in a bare path and prints "[Image blocked]". */
function remarkWorkdirImages(projectId: string) {
  return () => (tree: Root) => {
    visit(tree, "image", (node) => {
      node.url = fileImageSrc(node.url, projectId)
    })
  }
}

// `allowedTags` only takes effect while `rehypePlugins` stays the streamdown
// default. Passing that prop here would silently drop entity-ref sanitization.
const allowedTags = { "entity-ref": ["kind", "refid"] }

/** The `entity-ref` custom element `remarkEntityRefs` produces, once sanitized back into
 * JSX. Renders the chip for the three known kinds, falling back to its (normally absent)
 * children otherwise, since the plugin only ever emits a known kind. */
function EntityRefElement({ kind, refid, children }: Record<string, unknown> & ExtraProps) {
  if (typeof kind === "string" && typeof refid === "string" && isRefKind(kind)) {
    return <ReferenceChip kind={kind} id={refid} />
  }
  return <>{children as ReactNode}</>
}

const components = {
  "entity-ref": EntityRefElement,
  table: AnswerTableRoot,
  thead: AnswerThead,
  tbody: AnswerTbody,
  tr: AnswerTr,
  th: AnswerTh,
  td: AnswerTd,
}

interface ResponseProps {
  children: string
  className?: string
}

/** Markdown for assistant prose. Safe to feed a half-finished stream. */
function Response({ children, className }: ResponseProps) {
  const ref = useRef<HTMLDivElement>(null)
  const projectId = useContext(ChatProjectContext)
  const remark = useMemo(
    () => (projectId ? [...remarkPlugins, remarkWorkdirImages(projectId)] : remarkPlugins),
    [projectId],
  )

  // Tag single-line code blocks so the language label can yield to the copy
  // button only where they would overlap. Re-runs as the stream mutates the DOM.
  useEffect(() => {
    const root = ref.current
    if (!root) return
    const mark = () => {
      const bodies = root.querySelectorAll('[data-streamdown="code-block-body"]')
      for (const el of Array.from(bodies)) {
        const text = (el.textContent ?? "").replace(/\n+$/, "")
        el.toggleAttribute("data-single-line", !text.includes("\n"))
      }
    }
    mark()
    const observer = new MutationObserver(mark)
    observer.observe(root, {
      childList: true,
      subtree: true,
      characterData: true,
    })
    return () => observer.disconnect()
  }, [children])

  return (
    <div ref={ref} data-slot="ai-response" className={cn("text-thread break-words", className)}>
      <Streamdown
        className="space-y-2"
        parseIncompleteMarkdown
        lineNumbers={false}
        plugins={plugins}
        controls={controls}
        remarkPlugins={remark}
        allowedTags={allowedTags}
        components={components}
        BlockComponent={AnswerBlock}
      >
        {children}
      </Streamdown>
    </div>
  )
}

export { Response }
