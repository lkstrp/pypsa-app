/** A display-only caret replay of an agent's edit, its transactions never change the document or enter undo history. */
import type { Editor } from "@tiptap/core"
import { Extension } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import { Plugin, PluginKey } from "@tiptap/pm/state"
import type { EditorState } from "@tiptap/pm/state"
import { Decoration, DecorationSet, type EditorView } from "@tiptap/pm/view"
import { MOTION } from "@/lib/chart-style"

interface ReplayRange {
  from: number
  to: number
  oldText: string
}
/** Ordered ranges in positions of the new document. */
export type Replay = ReplayRange[]

interface Unit {
  node: PMNode
  start: number
  text: string
  opaque: boolean
  heading: boolean
}

const CONTAINERS = new Set([
  "blockquote",
  "bulletList",
  "orderedList",
  "listItem",
  "taskList",
  "taskItem",
])
/** Unit-count product above which alignment is skipped. */
const MAX_CELLS = 4_000_000
/** Changed old times new paragraphs above which the edit swaps plainly, each pair compares all its words. */
const MAX_PARAGRAPH_PAIRS = 100_000

function flatten(node: PMNode, contentStart: number, out: Unit[]): Unit[] {
  node.forEach((child, offset) => {
    const pos = contentStart + offset
    if (child.isTextblock && !child.type.spec.code) {
      let atom = false
      child.forEach((c) => {
        if (!c.isText) atom = true
      })
      out.push({
        node: child,
        start: pos + 1,
        text: child.textContent,
        opaque: atom,
        heading: child.type.name === "heading",
      })
    } else if (CONTAINERS.has(child.type.name)) {
      flatten(child, pos + 1, out)
    } else {
      out.push({ node: child, start: pos, text: "", opaque: true, heading: false })
    }
  })
  return out
}

const TOKEN = /[\p{L}\p{N}_]+|\s+|[^\p{L}\p{N}_\s]+/gu
const isWord = (t: string) => /[\p{L}\p{N}_]/u.test(t)

const wordsOf = (tokens: readonly string[]) => tokens.filter(isWord)
/** Most of the shorter text's words survive, else the pair is a rewrite. */
const mostSurvive = (kept: number, a: number, b: number) => 2 * kept > Math.min(a, b)

/** Longest common subsequence lengths of the suffixes of two lists, `[i][j]` for those starting at `i` and `j`. */
function lcsTable(n: number, m: number, same: (i: number, j: number) => boolean): Uint32Array[] {
  const lcs = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1))
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      lcs[i][j] = same(i, j) ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
  return lcs
}

interface Pair {
  /** The changed places in order, offsets in the new text. A rewrite is one place. */
  places: ReplayRange[]
  /** Surviving words, 0 for a rewrite. */
  kept: number
}

function comparePair(oldText: string, newText: string): Pair {
  const a: string[] = oldText.match(TOKEN) ?? []
  const b: string[] = newText.match(TOKEN) ?? []
  let p = 0
  while (p < a.length && p < b.length && a[p] === b[p]) p++
  let q = 0
  while (q < a.length - p && q < b.length - p && a[a.length - 1 - q] === b[b.length - 1 - q]) q++
  const n = a.length - p - q
  const m = b.length - p - q
  if (n === 0 && m === 0) return { places: [], kept: wordsOf(a).length }

  // Token index spans of each changed place. A place reaches over a gap that keeps no word.
  const spans: { a0: number; a1: number; b0: number; b1: number }[] = []
  let kept = wordsOf([...a.slice(0, p), ...a.slice(a.length - q)]).length
  if (n * m <= MAX_CELLS) {
    const same = (i: number, j: number) => a[p + i] === b[p + j]
    const lcs = lcsTable(n, m, same)
    let i = 0
    let j = 0
    let wordSince = true
    while (i < n || j < m) {
      if (i < n && j < m && same(i, j)) {
        if (isWord(a[p + i])) {
          kept++
          wordSince = true
        }
        i++
        j++
        continue
      }
      if (wordSince) spans.push({ a0: p + i, a1: p + i, b0: p + j, b1: p + j })
      wordSince = false
      if (j >= m || (i < n && lcs[i + 1][j] >= lcs[i][j + 1])) i++
      else j++
      const span = spans[spans.length - 1]
      span.a1 = p + i
      span.b1 = p + j
    }
  }
  const sharesWords = mostSurvive(kept, wordsOf(a).length, wordsOf(b).length)
  if (!sharesWords || !spans.length)
    spans.splice(0, spans.length, { a0: p, a1: a.length - q, b0: p, b1: b.length - q })
  const chars = (tokens: string[], end: number) => tokens.slice(0, end).join("").length
  return {
    places: spans.map((s) => ({
      from: chars(b, s.b0),
      to: chars(b, s.b1),
      oldText: a.slice(s.a0, s.a1).join(""),
    })),
    kept: sharesWords ? kept : 0,
  }
}

/** Index pairs of a changed run's old and new paragraphs that share most words, in document order. */
function matchByWords(oldRun: readonly Unit[], newRun: readonly Unit[]): [number, number][] {
  const words = (u: Unit) => wordsOf(u.text.match(TOKEN) ?? [])
  const olds = oldRun.map(words)
  const news = newRun.map(words)
  const counts = news.map((list) => {
    const bag = new Map<string, number>()
    for (const w of list) bag.set(w, (bag.get(w) ?? 0) + 1)
    return bag
  })
  /** How many words the two share, 0 when they are not one paragraph edited. */
  const shared = (i: number, j: number) => {
    if (oldRun[i].heading !== newRun[j].heading) return 0
    const used = new Map<string, number>()
    let n = 0
    for (const w of olds[i]) {
      const u = used.get(w) ?? 0
      if (u >= (counts[j].get(w) ?? 0)) continue
      used.set(w, u + 1)
      n++
    }
    return mostSurvive(n, olds[i].length, news[j].length) ? n : 0
  }
  const weight = olds.map((_, i) => news.map((_, j) => shared(i, j)))
  const best = Array.from({ length: olds.length + 1 }, () => new Uint32Array(news.length + 1))
  for (let i = olds.length - 1; i >= 0; i--)
    for (let j = news.length - 1; j >= 0; j--)
      best[i][j] = Math.max(
        best[i + 1][j],
        best[i][j + 1],
        weight[i][j] ? weight[i][j] + best[i + 1][j + 1] : 0,
      )
  const out: [number, number][] = []
  let i = 0
  let j = 0
  while (i < olds.length && j < news.length) {
    if (weight[i][j] && best[i][j] === weight[i][j] + best[i + 1][j + 1]) out.push([i++, j++])
    else if (best[i + 1][j] >= best[i][j + 1]) i++
    else j++
  }
  return out
}

/** The ranges to play for the edit from `before` to `after`, or null when it is a plain swap. */
export function replayPlan(before: PMNode, after: PMNode): Replay | null {
  const a = flatten(before, 0, [])
  const b = flatten(after, 0, [])
  if (!a.some((u) => u.text.trim())) return null

  const same = (x: Unit, y: Unit) => x.node.eq(y.node)
  let head = 0
  while (head < a.length && head < b.length && same(a[head], b[head])) head++
  let tail = 0
  while (
    tail < a.length - head &&
    tail < b.length - head &&
    same(a[a.length - 1 - tail], b[b.length - 1 - tail])
  )
    tail++
  const oldMid = a.slice(head, a.length - tail)
  const newMid = b.slice(head, b.length - tail)
  if (!oldMid.length && !newMid.length) return null
  if (oldMid.length * newMid.length > MAX_PARAGRAPH_PAIRS) return null

  const n = oldMid.length
  const m = newMid.length
  const lcs = lcsTable(n, m, (i, j) => same(oldMid[i], newMid[j]))

  const ranges: Replay = []
  /** The words a unit weighs when telling an edit from a rewrite, 1 for a wordless block such as a chart. */
  const weigh = (u: Unit) => {
    if (u.heading || u.node.type.name === "horizontalRule") return 0
    const words = wordsOf(u.node.textContent.match(TOKEN) ?? []).length
    return u.opaque ? Math.max(1, words) : words
  }
  const weighAll = (units: Unit[]) => units.reduce((sum, u) => sum + weigh(u), 0)
  let survived = weighAll([...a.slice(0, head), ...a.slice(a.length - tail)])
  let opaque = false

  /** Plays the paragraphs between two matched ones, paired by index. */
  const play = (oldRun: Unit[], newRun: Unit[], newStart: number) => {
    const paired = Math.min(oldRun.length, newRun.length)
    for (let k = 0; k < paired; k++) {
      const o = oldRun[k]
      const u = newRun[k]
      const pair = comparePair(o.text, u.text)
      if (!u.heading) survived += pair.kept
      for (const r of pair.places)
        ranges.push({ from: u.start + r.from, to: u.start + r.to, oldText: r.oldText })
    }
    for (const u of newRun.slice(paired))
      if (u.text) ranges.push({ from: u.start, to: u.start + u.text.length, oldText: "" })
    if (oldRun.length > paired) {
      const gap = newStart + newRun.length
      const prev = b[gap - 1]
      const next = b[gap]
      const at =
        prev && !prev.opaque
          ? prev.start + prev.text.length
          : next && !next.opaque
            ? next.start
            : null
      if (at !== null)
        for (const o of oldRun.slice(paired))
          if (o.text) ranges.push({ from: at, to: at, oldText: o.text })
    }
  }

  const flush = (oldRun: Unit[], newRun: Unit[], newStart: number) => {
    if ([...oldRun, ...newRun].some((u) => u.opaque)) opaque = true
    if (opaque) return
    let o = 0
    let u = 0
    for (const [i, j] of matchByWords(oldRun, newRun)) {
      play(oldRun.slice(o, i), newRun.slice(u, j), newStart + u)
      play([oldRun[i]], [newRun[j]], newStart + j)
      o = i + 1
      u = j + 1
    }
    play(oldRun.slice(o), newRun.slice(u), newStart + u)
  }

  let i = 0
  let j = 0
  let oldRun: Unit[] = []
  let newRun: Unit[] = []
  let runStart = head
  while (i < n && j < m) {
    if (same(oldMid[i], newMid[j])) {
      flush(oldRun, newRun, runStart)
      survived += weigh(oldMid[i])
      oldRun = []
      newRun = []
      i++
      j++
      runStart = head + j
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) oldRun.push(oldMid[i++])
    else newRun.push(newMid[j++])
  }
  oldRun.push(...oldMid.slice(i))
  newRun.push(...newMid.slice(j))
  flush(oldRun, newRun, runStart)

  if (opaque || !ranges.length) return null
  if (!mostSurvive(survived, weighAll(a), weighAll(b))) return null
  return ranges
}

interface Segment {
  selectMs: number
  charMs: number
}
interface Timeline {
  segments: Segment[]
  totalMs: number
}
interface Step {
  index: number
  phase: "select" | "type"
  typed: number
}
interface ReplayState {
  replay: Replay
  timeline: Timeline
  step: Step
}

function timelineOf(replay: Replay): Timeline {
  const { budgetMs, selectMs, charMs, frameMs } = MOTION.caret
  const natural = replay.reduce(
    (sum, r) => sum + (r.oldText ? selectMs : 0) + charMs * (r.to - r.from),
    0,
  )
  // Reserves a frame at each end of the loop.
  const scale = Math.min(1, Math.max(0, budgetMs - 2 * frameMs) / natural)
  const segments = replay.map((r) => ({
    selectMs: r.oldText ? selectMs * scale : 0,
    charMs: charMs * scale,
  }))
  const totalMs = replay.reduce(
    (sum, r, k) => sum + segments[k].selectMs + segments[k].charMs * (r.to - r.from),
    0,
  )
  return { segments, totalMs }
}

/** The visible step at `elapsed` ms, or null once the replay has played out. */
function stepAt(replay: Replay, timeline: Timeline, elapsed: number): Step | null {
  if (elapsed >= timeline.totalMs) return null
  let t = elapsed
  for (let index = 0; index < replay.length; index++) {
    const seg = timeline.segments[index]
    const chars = replay[index].to - replay[index].from
    if (t < seg.selectMs) return { index, phase: "select", typed: 0 }
    t -= seg.selectMs
    const typeMs = seg.charMs * chars
    if (t < typeMs) return { index, phase: "type", typed: Math.floor(t / seg.charMs) }
    t -= typeMs
  }
  return null
}

const sameStep = (a: Step, b: Step) =>
  a.index === b.index && a.phase === b.phase && a.typed === b.typed

const KEY = new PluginKey<ReplayState | null>("agentCaret")

function caretNode(withOld?: string): HTMLElement {
  const wrap = document.createElement("span")
  wrap.className = "agent-caret-widget"
  wrap.setAttribute("aria-hidden", "true")
  wrap.contentEditable = "false"
  if (withOld) {
    const old = document.createElement("span")
    old.className = "agent-caret-old"
    old.textContent = withOld
    wrap.append(old)
  }
  const caret = document.createElement("span")
  caret.className = "agent-caret"
  const tag = document.createElement("span")
  tag.className = "agent-caret-tag"
  tag.textContent = "Agent"
  caret.append(tag)
  wrap.append(caret)
  return wrap
}

/** The old text of a place whose turn has not come, drawn as plain text. */
function pendingNode(oldText: string): HTMLElement {
  const old = document.createElement("span")
  old.className = "agent-caret-widget"
  old.setAttribute("aria-hidden", "true")
  old.textContent = oldText
  return old
}

function decorationsOf(state: EditorState): DecorationSet | null {
  const s = KEY.getState(state)
  if (!s) return null
  const decos: Decoration[] = []
  const hide = (from: number, to: number) => {
    if (to > from) decos.push(Decoration.inline(from, to, { class: "agent-caret-hidden" }))
  }

  s.replay.forEach((r, index) => {
    if (index < s.step.index) return
    if (index > s.step.index) {
      hide(r.from, r.to)
      if (r.oldText)
        decos.push(
          Decoration.widget(r.from, () => pendingNode(r.oldText), {
            side: -1,
            key: `pending-${index}`,
          }),
        )
      return
    }
    if (s.step.phase === "select") {
      hide(r.from, r.to)
      decos.push(
        Decoration.widget(r.from, () => caretNode(r.oldText), {
          side: -1,
          key: `old-${index}`,
        }),
      )
    } else {
      const at = r.from + s.step.typed
      hide(at, r.to)
      decos.push(Decoration.widget(at, () => caretNode(), { side: -1, key: `caret-${index}` }))
    }
  })
  return DecorationSet.create(state.doc, decos)
}

function end(view: EditorView) {
  if (KEY.getState(view.state)) view.dispatch(view.state.tr.setMeta(KEY, { end: true }))
}

function createPlugin() {
  return new Plugin<ReplayState | null>({
    key: KEY,
    state: {
      init: () => null,
      apply(tr, value) {
        const meta = tr.getMeta(KEY) as { end?: true; start?: ReplayState; step?: Step } | undefined
        if (meta?.end) return null
        if (meta?.start) return meta.start
        if (!value) return null
        if (tr.docChanged) return null
        if (meta?.step) return { ...value, step: meta.step }
        return value
      },
    },
    props: {
      decorations: (state) => decorationsOf(state),
      handleDOMEvents: {
        mousedown: (view) => void end(view),
        pointerdown: (view) => void end(view),
        keydown: (view) => void end(view),
        paste: (view) => void end(view),
        compositionstart: (view) => void end(view),
      },
    },
    view(editorView) {
      let frame = 0
      let origin: number | null = null
      const stop = () => {
        if (frame) cancelAnimationFrame(frame)
        frame = 0
        origin = null
      }
      const tick = (now: number) => {
        frame = 0
        const s = KEY.getState(editorView.state)
        if (!s) return
        origin ??= now
        const step = stepAt(s.replay, s.timeline, now - origin)
        if (!step) return end(editorView)
        if (!sameStep(step, s.step))
          editorView.dispatch(
            editorView.state.tr.setMeta(KEY, { step }).setMeta("addToHistory", false),
          )
        frame = requestAnimationFrame(tick)
      }
      // A reconfigure re-creates this view over the old state, so a running replay restarts here.
      if (KEY.getState(editorView.state)) frame = requestAnimationFrame(tick)
      return {
        update(view, prev) {
          const was = !!KEY.getState(prev)
          const now = !!KEY.getState(view.state)
          if (now && !was) {
            stop()
            frame = requestAnimationFrame(tick)
          } else if (!now && was) stop()
        },
        destroy: stop,
      }
    },
  })
}

/** Plays a `replayPlan` over the document the editor already holds. */
export function startReplay(editor: Editor, replay: Replay): void {
  const { view } = editor
  const timeline = timelineOf(replay)
  const step: Step = { index: 0, phase: replay[0].oldText ? "select" : "type", typed: 0 }
  view.dispatch(
    view.state.tr
      .setMeta(KEY, { start: { replay, timeline, step } })
      .setMeta("addToHistory", false),
  )
}

export function endReplay(editor: Editor): void {
  if (editor.isDestroyed) return
  end(editor.view)
}

export const AgentCaret = Extension.create({
  name: "agentCaret",
  addProseMirrorPlugins() {
    return [createPlugin()]
  },
})
