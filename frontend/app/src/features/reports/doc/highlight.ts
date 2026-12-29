/**
 * Syntax highlighting for every code block, as inline decorations over shiki tokens carrying
 * both theme colors. A block renders plain until its grammar loads, then its blocks refresh.
 */
import { Extension } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import { Plugin, PluginKey, type Transaction } from "@tiptap/pm/state"
import { AttrStep } from "@tiptap/pm/transform"
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view"
import { createHighlighterCore, type HighlighterCore } from "shiki/core"
import { createJavaScriptRegexEngine } from "shiki/engine/javascript"
import { bundledLanguages } from "shiki/langs"
import { bundledThemes } from "shiki/themes"
import { DIFF_THEME } from "@/lib/diff-theme"

const CODE_BLOCK = "codeBlock"

const key = new PluginKey<DecorationSet>("codeHighlight")

/** How long loaded grammars collect before one refresh decorates their blocks. */
const REFRESH_DELAY_MS = 50

let highlighter: HighlighterCore | null = null
let highlighterLoad: Promise<HighlighterCore> | null = null
const languageLoads = new Map<string, Promise<boolean>>()

function loadHighlighter(): Promise<HighlighterCore> {
  highlighterLoad ??= createHighlighterCore({
    themes: [bundledThemes[DIFF_THEME.light], bundledThemes[DIFF_THEME.dark]],
    langs: [],
    engine: createJavaScriptRegexEngine({ forgiving: true }),
  }).then((h) => (highlighter = h))
  return highlighterLoad
}

function loadLanguage(lang: string): Promise<boolean> {
  let load = languageLoads.get(lang)
  if (!load) {
    const grammar = bundledLanguages[lang as keyof typeof bundledLanguages]
    load = (grammar ? loadHighlighter().then((h) => h.loadLanguage(grammar)) : Promise.resolve())
      .catch((error: unknown) => {
        console.warn(`code highlighting: failed to load ${lang}`, error)
      })
      .then(() => highlighter?.getLoadedLanguages().includes(lang) ?? false)
    languageLoads.set(lang, load)
  }
  return load
}

/** The shiki language for a block's info string, `{python} echo=false` and `Python` both give `python`. */
export function highlightLanguage(language: string | null | undefined): string | null {
  const info = language?.trim() ?? ""
  const cell = /^\{([^}\s]*)\}/.exec(info)
  const name = (cell ? cell[1] : info.split(/\s+/)[0]).toLowerCase()
  return name || null
}

/** Decorations for one code block at `pos`, or null when its grammar is not loaded yet. */
function blockDecorations(node: PMNode, pos: number, lang: string | null): Decoration[] | null {
  if (!lang) return []
  if (!highlighter?.getLoadedLanguages().includes(lang)) return null
  const { tokens } = highlighter.codeToTokens(node.textContent, {
    lang,
    themes: DIFF_THEME,
    defaultColor: false,
  })
  const out: Decoration[] = []
  for (const token of tokens.flat()) {
    const style = Object.entries(token.htmlStyle ?? {})
      .map(([prop, value]) => `${prop}:${value}`)
      .join(";")
    if (!style || !token.content) continue
    const from = pos + 1 + token.offset
    out.push(Decoration.inline(from, from + token.content.length, { style }))
  }
  return out
}

/** Ranges of the final doc the transaction's steps wrote to, attr-only steps included. */
function touchedRanges(tr: Transaction): [number, number][] {
  const ranges: [number, number][] = []
  tr.steps.forEach((step, i) => {
    const rest = tr.mapping.slice(i + 1)
    if (step instanceof AttrStep) {
      const pos = rest.map(step.pos)
      ranges.push([pos, pos + 1])
    }
    step.getMap().forEach((_oldStart, _oldEnd, start, end) => {
      ranges.push([rest.map(start, -1), rest.map(end, 1)])
    })
  })
  return ranges
}

interface CodeHighlightOptions {
  /** Resolves true when the language's grammar is usable. */
  loadLanguage: (lang: string) => Promise<boolean>
}

/** Per editor, since a remount builds new plugins over the old plugin state. */
interface CodeHighlightStorage {
  /** Languages met before their grammar loaded, drained by the view hook. */
  pending: Set<string>
  requested: Set<string>
  /** Loaded grammars whose blocks still await a refresh. */
  loaded: Set<string>
  view: EditorView | null
  timer: ReturnType<typeof setTimeout> | undefined
}

export const CodeHighlight = Extension.create<CodeHighlightOptions, CodeHighlightStorage>({
  name: "codeHighlight",

  addOptions() {
    return { loadLanguage }
  },

  addStorage() {
    return {
      pending: new Set(),
      requested: new Set(),
      loaded: new Set(),
      view: null,
      timer: undefined,
    }
  },

  addProseMirrorPlugins() {
    const { loadLanguage } = this.options
    const store = this.storage
    const { pending, requested, loaded } = store

    const refresh = () => {
      store.timer = undefined
      const langs = [...loaded]
      loaded.clear()
      store.view?.dispatch(store.view.state.tr.setMeta(key, { refresh: langs }))
    }
    const schedule = () => {
      if (store.view && loaded.size) store.timer ??= setTimeout(refresh, REFRESH_DELAY_MS)
    }
    const drain = () => {
      for (const lang of pending) {
        if (requested.has(lang)) continue
        requested.add(lang)
        void loadLanguage(lang).then((usable) => {
          if (!usable) return
          loaded.add(lang)
          schedule()
        })
      }
      pending.clear()
    }

    /** Redecorates `blocks` in one go, since each change to a set walks the whole document. */
    const decorate = (
      set: DecorationSet,
      doc: PMNode,
      blocks: Map<number, PMNode>,
    ): DecorationSet => {
      const stale: Decoration[] = []
      const fresh: Decoration[] = []
      for (const [pos, node] of blocks) {
        const lang = highlightLanguage(node.attrs.language as string | null)
        for (const old of set.find(pos, pos + node.nodeSize)) stale.push(old)
        const next = blockDecorations(node, pos, lang)
        if (next === null && lang) pending.add(lang)
        for (const decoration of next ?? []) fresh.push(decoration)
      }
      return set.remove(stale).add(doc, fresh)
    }

    /** Decorates the plain blocks of `doc`, those in `only` if given. */
    const decoratePlain = (
      doc: PMNode,
      set = DecorationSet.empty,
      only?: Set<string>,
    ): DecorationSet => {
      const blocks = new Map<number, PMNode>()
      // Both the decorations and the walk are in document order.
      const present = set.find()
      let next = 0
      doc.descendants((node, pos) => {
        if (node.type.name !== CODE_BLOCK) return true
        while (next < present.length && present[next].from < pos) next += 1
        const isPlain = next === present.length || present[next].from >= pos + node.nodeSize
        const lang = highlightLanguage(node.attrs.language as string | null)
        if (isPlain && (!only || only.has(lang ?? ""))) blocks.set(pos, node)
        return false
      })
      return decorate(set, doc, blocks)
    }

    return [
      new Plugin<DecorationSet>({
        key,
        state: {
          init: (_config, state) => decoratePlain(state.doc),
          apply: (tr, set) => {
            const meta = tr.getMeta(key) as { refresh: string[] } | undefined
            if (meta) return decoratePlain(tr.doc, set, new Set(meta.refresh))
            if (!tr.docChanged) return set
            const blocks = new Map<number, PMNode>()
            for (const [from, to] of touchedRanges(tr)) {
              tr.doc.nodesBetween(
                Math.max(0, from),
                Math.min(to, tr.doc.content.size),
                (node, pos) => {
                  if (node.type.name !== CODE_BLOCK) return true
                  blocks.set(pos, node)
                  return false
                },
              )
            }
            return decorate(set.map(tr.mapping, tr.doc), tr.doc, blocks)
          },
        },
        props: {
          decorations: (state) => key.getState(state),
        },
        view: (editorView: EditorView) => {
          store.view = editorView
          drain()
          schedule()
          return {
            update: drain,
            destroy: () => {
              store.view = null
              clearTimeout(store.timer)
              store.timer = undefined
            },
          }
        },
      }),
    ]
  },
})
