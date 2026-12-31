/**
 * The report schema, StarterKit prose, tables, task lists, images, and the seven directive nodes, all
 * round-tripped through `@tiptap/markdown` via each node's `markdownTokenName` /
 * `parseMarkdown` / `renderMarkdown` / `markdownTokenizer`. `entityRef` is the odd one out,
 * an inline atom (`:run{id="…"}`) rather than a block leaf/container directive, see
 * `entity-ref-node.ts` for why it needs its own inline-level tokenizer. Heading levels are widened to
 * the full 1-6 even though only H2/H3 ever get inserted, because the markdown parser keeps
 * a heading's real level regardless of `levels`, and `renderHTML` draws any level missing
 * from that list as `levels[0]`, so a narrower range would misrender content it still
 * parses and re-serializes correctly.
 *
 * Raw HTML is never rendered or executed, nothing here adds an HTML node or a pass-through
 * parse rule. `OpaqueBlock` keeps HTML blocks and comments, and `OpaqueInline` keeps inline
 * HTML and a mid-paragraph `$$…$$` (`INLINE_CLAIMS`), both written back verbatim and shown as a
 * chip. Other math is typed `inlineMath` and `blockMath` nodes, rendered with KaTeX.
 *
 * `slashMenu` and `atPicker` are the only extensions gated behind an option, since they're
 * interactive machinery with nothing to do in the read-only renderer
 * `newReportEditor({editable: false})` also serves. Their popups (`SlashMenu.tsx`,
 * `AtMenu.tsx`) are `.tsx` components, but the `@tiptap/suggestion` wiring that mounts them
 * through `ReactRenderer` is a plain constructor call, not JSX, so it lives here in this
 * `.ts` module instead. `renderSuggestion` is the one lifecycle factory both share, closed
 * over whichever popup component the caller passes it.
 */
import type { ComponentType } from "react"
import type { Extensions } from "@tiptap/core"
import { Extension, getExtensionField, InputRule, PasteRule } from "@tiptap/core"
import type { Mark } from "@tiptap/core"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import type { Transaction } from "@tiptap/pm/state"
import { Markdown } from "@tiptap/markdown"
import { Lexer, type marked } from "marked"
import { Placeholder } from "@tiptap/extensions"
import { preprocessTablePipes, Table, TableKit } from "@tiptap/extension-table"
import { StarterKit } from "@tiptap/starter-kit"
import { ReactRenderer } from "@tiptap/react"
import Suggestion, {
  type SuggestionFloatingUiOptions,
  type SuggestionProps,
} from "@tiptap/suggestion"
import { AtMenu } from "../AtMenu"
import type { AtItem, AtPickerOptions } from "../at-items"
import { SlashMenu } from "../SlashMenu"
import { SLASH_ITEMS, type SlashItem } from "../slash-items"
import { AgentCaret } from "./agent-caret"
import { CalloutNode } from "./callout"
import { ReportCodeBlock } from "./code-block"
import { markdownDestination } from "./destination"
import { ENTITY_REF_NAME, EntityRefNode } from "./entity-ref-node"
import { ReportImage } from "./image-node"
import { ChartDirective } from "./chart-node"
import { CodeHighlight } from "./highlight"
import { ReportHighlight } from "./highlight-mark"
import { ReportListItem, ReportOrderedList, ReportTaskItem, ReportTaskList } from "./list-item"
import { reportMathExtensions } from "./math-node"
import { numericColumns } from "./numeric-columns"
import { OpaqueBlock } from "./opaque-block"
import { keepMarkedOpaqueWhole, OpaqueInline } from "./opaque-inline"
import { opensOrderedList } from "./ordered-list-tokenizer"
import { blockScope, opensTable, reportMarked } from "./report-marked"
import { RowContainer } from "./row-node"
import { SoftBreakClipboard } from "./soft-break"
import { TableDirective } from "./table-directive-node"
import { inlineStart, lineAt, neverStarts } from "./tokenizer-start"

function writeLinkDestination(link: Mark): Mark {
  return link.extend({
    addAttributes() {
      return {
        ...this.parent?.(),
        // The default parser turns a title such as "01" into a number.
        title: { default: null, parseHTML: (el: HTMLElement) => el.getAttribute("title") },
      }
    },
    renderMarkdown: (node, helpers) =>
      `[${helpers.renderChildren(node)}]` +
      markdownDestination(node.attrs?.href ?? "", node.attrs?.title ?? ""),
  })
}

/** The stock code mark excludes every other one, so a paste would drop the link or bold around code. */
function allowMarksOnCode(code: Mark): Mark {
  // The lowest priority is written innermost, as a delimiter inside the backticks would be text.
  return code.extend({ excludes: "", priority: 1, addPasteRules: () => [] })
}

/**
 * The stock code paste rule, apart from the mark so it keeps its place among the other rules. It
 * clears the marks they set between the backticks, as the stock exclusion did.
 */
function codePasteRules(code: Mark): Extension {
  return Extension.create({
    name: "codePasteRules",
    addPasteRules() {
      const type = this.editor.schema.marks.code
      const stock = getExtensionField<() => PasteRule[]>(code, "addPasteRules", { ...this, type })
      return stock().map(
        ({ find, handler }) =>
          new PasteRule({
            find,
            handler: (props) => {
              props.state.tr.removeMark(props.range.from, props.range.to)
              return handler(props)
            },
          }),
      )
    },
  })
}

/** Code is literal, so `__init__` in it does not turn bold, typed or pasted. The stock exclusion did this too. */
function skipCode(mark: Mark): Mark {
  return mark.extend({
    addInputRules() {
      const { code } = this.editor.schema.marks
      return (this.parent?.() ?? []).map(
        ({ find, handler, undoable }) =>
          new InputRule({
            find,
            undoable,
            handler: (props) => {
              const { state, range, match } = props
              const from = range.from + match[0].search(/\S/)
              return state.doc.rangeHasMark(from, range.to, code) ? null : handler(props)
            },
          }),
      )
    },
    addPasteRules() {
      const { code } = this.editor.schema.marks
      return (this.parent?.() ?? []).map(
        ({ find, handler }) =>
          new PasteRule({
            find,
            handler: (props) => {
              const { state, range, match } = props
              // A match may start with the space before it, which can be code of its own.
              const from = range.to - match[0].trimStart().length
              return state.doc.rangeHasMark(from, range.to, code) ? null : handler(props)
            },
          }),
      )
    },
  })
}

// Replaces the stock open-on-click handler, which calls `window.open` without `noopener`.
function openLinkWithoutOpener(link: Mark): Mark {
  return link.extend({
    addProseMirrorPlugins() {
      const openOnClick = new Plugin({
        props: {
          handleClick: (view, _pos, event) => {
            if (event.button !== 0 || !view.editable) return false
            const anchor = (event.target as Element).closest("a")
            if (!anchor?.href || !view.dom.contains(anchor)) return false
            window.open(anchor.href, "_blank", "noopener,noreferrer")
            return true
          },
        },
      })
      return [...(this.parent?.() ?? []), openOnClick]
    },
  })
}

const underlineStart = inlineStart(/\+\+/)

function boundUnderlineStart(underline: Mark): Mark {
  return underline.extend({
    markdownTokenizer: { ...underline.config.markdownTokenizer!, start: underlineStart },
  })
}

// Bold, italic, strike, link and the rest keep a span holding math or a chip whole.
const ReportStarterKit = StarterKit.extend({
  addExtensions() {
    return (this.parent?.() ?? []).flatMap((ext) => {
      if (ext.type !== "mark") return ext
      const bounded = ext.name === "underline" ? boundUnderlineStart(ext as Mark) : (ext as Mark)
      const mark = keepMarkedOpaqueWhole(bounded)
      if (mark.name === "code") return [allowMarksOnCode(mark), codePasteRules(mark)]
      return skipCode(
        mark.name === "link" ? openLinkWithoutOpener(writeLinkDestination(mark)) : mark,
      )
    })
  },
})

const DELIMITER_ROW = /^[ \t|:]*-[ \t|:-]*$/
/** A line that a quote or a bullet list takes before the table rule. */
const QUOTE_OR_BULLET = /^ {0,3}(?:>|[-+*][ \t]+\S)/
const stockTable = Table.config.markdownTokenizer!
/** Set while two lines are lexed to see what takes them, which would reenter this tokenizer. */
let tryingHeader = false

/**
 * The stock table tokenizer splits all the source it is given at every block, so it only gets
 * the text marked reads as a table.
 */
const tableTokenizer: typeof stockTable = {
  ...stockTable,
  // marked ends a paragraph before a table itself.
  start: neverStarts,
  tokenize(src, tokens, lexer) {
    if (tryingHeader) return undefined
    const header = lineAt(src, 0)
    const delimiter = lineAt(src, header.length + 1)
    if (!delimiter.includes("|") || !DELIMITER_ROW.test(delimiter)) return undefined
    // Lexing these below would read all the nesting under them, once more at every level.
    if (QUOTE_OR_BULLET.test(header) || opensOrderedList(header)) return undefined
    // The stock tokenizer escapes the pipes in code spans before it counts cells.
    if (!opensTable(src, preprocessTablePipes)) return undefined
    const { queued, tokens: read } = blockScope() ?? {}
    const before = queued?.length ?? 0
    // Another rule, such as a link definition, may take the header line, and the body rule does not
    // stop there.
    const lines = preprocessTablePipes(`${header}\n${delimiter}`)
    const links = read?.links
    // A definition the trial reads may be paragraph text in the report.
    if (read) read.links = {}
    tryingHeader = true
    let first: string | undefined
    try {
      first = lexer.blockTokens!(lines)[0]?.type
    } finally {
      tryingHeader = false
      if (queued) queued.length = before
      if (read && links) read.links = links
    }
    if (first !== "table") return undefined
    const table = Lexer.rules.block.gfm.table.exec(src)
    if (!table) return undefined
    const token = stockTable.tokenize(table[0], tokens, lexer)
    // marked writes a continued paragraph into the last queued entry, which a failed trial must drop.
    if (!token && queued) queued.length = before
    return token
  },
}

const ReportTableKit = TableKit.extend({
  addExtensions() {
    return (this.parent?.() ?? []).map((ext) =>
      ext.name === "table"
        ? (ext as typeof Table).extend({
            markdownTokenizer: tableTokenizer,
            // The stock cell renderer trims each line with a pattern that is quadratic on a long
            // space run, and collapses the runs after.
            renderMarkdown(node, helpers, context) {
              const renderChildren: typeof helpers.renderChildren = (nodes, separator) =>
                helpers.renderChildren(nodes, separator).replace(/[ \t]+/g, " ")
              return this.parent?.(node, { ...helpers, renderChildren }, context) ?? ""
            },
          })
        : ext,
    )
  },
})

export function reportExtensions(
  opts: {
    placeholder?: string
    slashMenu?: boolean
    atPicker?: AtPickerOptions
    projectId?: string
    getReportId?: () => string | undefined
  } = {},
): Extensions {
  const math = reportMathExtensions()
  return [
    ReportStarterKit.configure({
      codeBlock: false,
      listItem: false,
      orderedList: false,
      heading: { levels: [1, 2, 3, 4, 5, 6] },
      link: { openOnClick: false },
    }),
    ReportCodeBlock,
    ReportListItem,
    ReportOrderedList,
    CodeHighlight,
    skipCode(ReportHighlight),
    ReportTableKit,
    numericColumns(),
    ReportTaskList,
    // The library's node view never sets `data-type` on the `li`, which the CSS and e2e selectors need.
    ReportTaskItem.configure({ nested: true, HTMLAttributes: { "data-type": "taskItem" } }),
    ReportImage.configure({ projectId: opts.projectId }),
    CalloutNode,
    ChartDirective.configure({
      projectId: opts.projectId,
      getReportId: opts.getReportId,
    }),
    TableDirective.configure({ projectId: opts.projectId }),
    RowContainer,
    math.blockMath,
    OpaqueBlock,
    EntityRefNode,
    math.inlineMath,
    math.mathEdit,
    OpaqueInline,
    SoftBreakClipboard,
    // An instance of its own, or every editor adds its tokenizers to the shared global one.
    Markdown.configure({ marked: reportMarked() as unknown as typeof marked }),
    AgentCaret,
    Placeholder.configure({ placeholder: opts.placeholder }),
    ...(opts.slashMenu ? [SlashCommand.configure({ projectId: opts.projectId })] : []),
    ...(opts.atPicker ? [AtMention.configure({ getItems: opts.atPicker.getItems })] : []),
  ]
}

/** Only fires at an empty paragraph, the block holds nothing but the trigger and whatever's
 *  been typed since. Reads the block off `transaction`, not `editor.state`, because
 *  `shouldShow` runs from inside the suggestion plugin's own `apply` while that transaction
 *  is still being folded into a new state, so `editor.state` at that point is still the
 *  state from *before* this transaction. */
function shouldShowAtEmptyBlock({
  query,
  transaction,
}: {
  query: string
  transaction: Transaction
}): boolean {
  const { $from } = transaction.selection
  return $from.parent.type.name === "paragraph" && $from.parent.textContent === `/${query}`
}

export interface SuggestionMenuProps<T> {
  items: T[]
  selectedIndex: number
  onHighlight: (index: number) => void
  onSelect: (item: T) => void
}

/** The suggestion's `render()` lifecycle, mounts `Component` through `ReactRenderer` and
 * keeps it in step with the plugin's own state (items, the highlighted row) and keyboard
 * navigation. Shared by the slash and `@` menus, which differ only in which component this
 * closes over and which items/command their own `Suggestion` plugin feeds it. */
function renderSuggestion<T>(Component: ComponentType<SuggestionMenuProps<T>>) {
  return () => {
    let component: ReactRenderer<unknown, SuggestionMenuProps<T>> | null = null
    let unmount: (() => void) | null = null
    let selectedIndex = 0
    let currentItems: T[] = []
    let isLoading = false
    let select: (item: T) => void = () => {}

    const highlight = (index: number) => {
      if (currentItems.length === 0) return
      selectedIndex = ((index % currentItems.length) + currentItems.length) % currentItems.length
      component?.updateProps({
        items: currentItems,
        selectedIndex,
        onHighlight: highlight,
        onSelect: select,
      })
    }

    /** Keeps `selectedIndex` in range when the filtered list shrinks under it, otherwise it
     *  points past the end of `currentItems` until an arrow key pulls it back in. Leaves
     *  `selectedIndex` untouched on a momentarily empty list, the suggestion view's own
     *  intermediate update with `items: []` before the filtered list resolves, rather than
     *  zeroing it on every keystroke. */
    const clampSelection = () => {
      if (currentItems.length === 0) return
      selectedIndex = Math.min(selectedIndex, currentItems.length - 1)
    }

    const teardown = () => {
      unmount?.()
      component?.destroy()
      component = null
      unmount = null
    }

    return {
      onStart: (props: SuggestionProps<T, T>) => {
        currentItems = props.items
        isLoading = props.loading
        selectedIndex = 0
        select = (item) => props.command(item)
        component = new ReactRenderer(Component, {
          editor: props.editor,
          props: { items: currentItems, selectedIndex, onHighlight: highlight, onSelect: select },
        })
        // `mount` positions against `props.clientRect`, falling back to a zero
        // `DOMRect` itself when there's nothing to measure yet - no reason to
        // skip mounting here and leave the popup (and its keyboard handling)
        // absent for that first frame.
        unmount = props.mount(component.element)
      },
      onUpdate: (props: SuggestionProps<T, T>) => {
        isLoading = props.loading
        // The `@` picker's async `items()` reports a transitional
        // `{loading: true, items: []}` before each fetch settles; keep the last resolved
        // list on screen instead of flashing the popup empty. The slash menu's `items()`
        // is synchronous, so `loading` never turns true there and this is a no-op for it.
        if (!props.loading) {
          currentItems = props.items
          clampSelection()
        }
        select = (item) => props.command(item)
        component?.updateProps({
          items: currentItems,
          selectedIndex,
          onHighlight: highlight,
          onSelect: select,
        })
      },
      onKeyDown: ({ event }: { event: KeyboardEvent }) => {
        // Escape isn't handled here, the suggestion plugin's own `handleKeyDown` already
        // dispatches a metadata-only exit transaction on Escape regardless of what this
        // returns, reaching `onExit` (= `teardown`) through the normal started/stopped
        // transition, so a second teardown here would be redundant.
        // A fetch is in flight: only hold the keystroke back when there's a stale
        // (non-empty) list still on screen to navigate/commit. An empty list, e.g. the
        // first open before any fetch has resolved, has no popup visible (`AtMenu` renders
        // nothing for zero items) and nothing to hold onto, so these fall through instead.
        if (event.key === "ArrowDown") {
          if (isLoading && currentItems.length > 0) return true
          highlight(selectedIndex + 1)
          return true
        }
        if (event.key === "ArrowUp") {
          if (isLoading && currentItems.length > 0) return true
          highlight(selectedIndex - 1)
          return true
        }
        if (event.key === "Enter") {
          if (isLoading && currentItems.length > 0) return true
          const item = currentItems[selectedIndex]
          // Nothing to select (a query matching zero items) - let Enter through rather
          // than swallowing a keystroke that does nothing here.
          if (!item) return false
          select(item)
          return true
        }
        return false
      },
      onExit: teardown,
    }
  }
}

// Both suggestion plugins default to the same internal key (`suggestion$`) unless told
// otherwise, which ProseMirror rejects once slashMenu and atPicker are both active on one
// editor (`Adding different instances of a keyed plugin`), so each gets its own.
const SLASH_SUGGESTION_KEY = new PluginKey("slashCommand")
const AT_SUGGESTION_KEY = new PluginKey("atMention")

const SlashCommand = Extension.create<{ projectId?: string }>({
  name: "slashCommand",

  addOptions() {
    return { projectId: undefined }
  },

  addProseMirrorPlugins() {
    return [
      Suggestion<SlashItem, SlashItem>({
        pluginKey: SLASH_SUGGESTION_KEY,
        editor: this.editor,
        char: "/",
        shouldShow: shouldShowAtEmptyBlock,
        items: ({ query }) =>
          SLASH_ITEMS.filter((item) => item.label.toLowerCase().includes(query.toLowerCase())),
        command: ({ editor, range, props }) => {
          editor.chain().focus().deleteRange(range).run()
          props.run(editor, { projectId: this.options.projectId })
        },
        render: renderSuggestion(SlashMenu),
      }),
    ]
  },
})

// floating-ui's `Middleware` type, read off the suggestion option so `@floating-ui/dom`
// (only a transitive dependency) is never imported directly.
type FloatingUiMiddleware = NonNullable<SuggestionFloatingUiOptions["middleware"]>[number]

/** Clamps a popup's left edge so it stays 8px inside the viewport. */
export function clampX(x: number, floatingWidth: number, viewportWidth: number): number {
  const min = 8
  const max = Math.max(min, viewportWidth - floatingWidth - 8)
  return Math.min(Math.max(x, min), max)
}

/** Keeps the `@` popup on screen when `@` is typed mid-line on a narrow viewport: `flip`
 *  only picks the vertical side, and this runs after it. */
const clampToViewport: FloatingUiMiddleware = {
  name: "clampToViewport",
  fn: ({ x, rects }) => ({
    x: clampX(x, rects.floating.width, document.documentElement.clientWidth),
  }),
}

/** The `@` reference picker, gated behind the `atPicker` option (see `reportExtensions`).
 *  Unlike the slash menu's empty-block gate, this uses `Suggestion`'s own default
 *  `shouldShow`, any text position, with `@` at the start of the block or after
 *  whitespace. */
const AtMention = Extension.create<AtPickerOptions>({
  name: "atMention",

  addOptions() {
    return { getItems: () => () => [] }
  },

  addProseMirrorPlugins() {
    return [
      Suggestion<AtItem, AtItem>({
        pluginKey: AT_SUGGESTION_KEY,
        editor: this.editor,
        char: "@",
        allowSpaces: false,
        items: ({ query }) => this.options.getItems()(query),
        floatingUi: { middleware: [clampToViewport] },
        command: ({ editor, range, props }) => {
          editor
            .chain()
            .focus()
            .deleteRange(range)
            .insertContent([
              { type: ENTITY_REF_NAME, attrs: { kind: props.kind, id: props.id } },
              { type: "text", text: " " },
            ])
            .run()
        },
        render: renderSuggestion(AtMenu),
      }),
    ]
  },
})
