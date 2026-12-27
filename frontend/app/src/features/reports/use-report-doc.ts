/**
 * The report being edited, and the policy for keeping it.
 *
 * The body's working truth is the Tiptap editor itself, not React state. The
 * document mutates through ProseMirror transactions on every keystroke, and
 * mirroring that into a rerun-on-every-edit React state would fight the
 * editor rather than host it. A save reads the editor fresh
 * (`editorMarkdown`) at flush time, the moment the debounce fires or the
 * tab closes, the same way the CodeMirror editor this replaces read its own
 * text at parse time. Metadata (name, timestamps, project and role) is
 * small and does live in React state, since renaming and the saved/saving
 * beat need to rerender.
 *
 * Saves are serialized and read the editor at flush time, so a burst of edits
 * cannot 409 against the app's own previous save. A save refused because
 * someone else saved first adopts the server's copy into both the metadata
 * and the editor's own content, so what's on screen is never behind what the
 * server actually holds, and says so with a toast. The edit that lost
 * the race is not simply thrown away, it stashes the same way a failed save
 * does, so reopening the tab (or a deliberate retry) can still bring it back.
 * Any other failure leaves the edit in place, in memory, and stashes it too.
 * There is no browser-local copy beyond that stash, a stale layout
 * resurfacing in one browser and nowhere else was worse than not saving.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { useNavigate } from "react-router"
import type { Editor } from "@tiptap/core"
import type { Node as PMNode } from "@tiptap/pm/model"
import type { ReportDocument } from "@/lib/api/types"
import {
  DocumentConflictError,
  isReportDocument,
  toast,
  useDocument,
  useSaveDocument,
} from "@/lib/api/queries"
import { canEdit } from "@/lib/roles"
import { registerReportRenamer } from "./rename-registry"
import { clearDirty, markDirty } from "@/workspace"
import { tabHref } from "@/workspace"
import { copyToClipboard } from "@/lib/clipboard"
import { useAtItems } from "./at-items"
import { clearStash, peekStash, stashDraft } from "./drafts"
import { adoptChartLines } from "./doc/chart-node"
import { editorMarkdown, newReportEditor } from "./doc/editor"
import { endReplay, replayPlan, startReplay } from "./doc/agent-caret"
import { useReducedMotion } from "@/lib/hooks/use-reduced-motion"
import { clearAgentEdit, onAgentEdit, takeAgentEdit } from "@/lib/report-edits"

const SAVE_DEBOUNCE_MS = 800
const PLACEHOLDER = "Write, press / for blocks, or ask the assistant"

export type SaveState = "saved" | "saving" | "error"

export interface ReportDoc {
  report: ReportDocument | null
  editor: Editor | null
  saveState: SaveState
  /** Why the last save failed, for the chip to show. null when nothing failed. */
  saveError: string | null
  /** Send the failed save again, without waiting for the next edit. */
  retry: () => void
  /** Rewrite the title. Schedules the save on the same beat as a body edit. */
  rename: (name: string) => void
  /** Fires any pending debounce, awaits the saves, and resolves whether no edit is left unsaved. */
  flush: () => Promise<boolean>
  /** Edits from an earlier session that were never saved, offered rather than applied. */
  draft: { markdown: string; restore: () => void; discard: () => void } | null
}

export function useReportDoc(
  projectId: string | undefined,
  reportId: string | undefined,
): ReportDoc {
  const { data } = useDocument(projectId, reportId)
  const fetched = isReportDocument(data) ? data : undefined
  const atItems = useAtItems(fetched && canEdit(fetched.effective_role) ? fetched.project_id : "")
  // The suggestion plugin reads the current function through this ref (via `getItems`), so no request
  // is issued per keystroke and a list landing later is seen by the next one.
  const atItemsRef = useRef(atItems)
  useEffect(() => {
    atItemsRef.current = atItems
  })
  const save = useSaveDocument()
  const navigate = useNavigate()

  const [meta, setMeta] = useState<ReportDocument | null>(null)
  const [editor, setEditor] = useState<Editor | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [stashedMarkdown, setStashedMarkdown] = useState<string | null>(null)
  // Read by `send`: a save landing while the banner is up must not clear the stash it offers.
  const draftOpen = useRef(false)
  // Saving comes from the mutation itself, not a local flag, so it tracks the
  // request in flight rather than the debounce waiting to send it.
  const saveState: SaveState = save.isPending ? "saving" : saveError ? "error" : "saved"

  // The metadata as the pending save will read it, since setState is not immediate.
  const current = useRef<ReportDocument | null>(null)
  const editorRef = useRef<Editor | null>(null)
  // The content of an editor a cleanup destroyed, to rebuild it when a hidden Activity shows again.
  const parked = useRef<string | null>(null)
  // Bumped every time a conflict adopts the server's copy. A save queued in
  // `chain` behind the one that conflicted captured its markdown before that
  // adoption, but by the time its turn comes up `current.current.version`
  // already matches the newly adopted token, so, read fresh, it would look
  // like a legitimate save and succeed, silently overwriting the co-author's
  // version with stale content. `flush` captures the generation a save is
  // queued under, `send` compares it against the live one and drops the send
  // if a conflict landed in between.
  const conflictGen = useRef(0)
  const apply = useCallback((next: ReportDocument) => {
    current.current = next
    setMeta(next)
  }, [])

  // A rename adds no version, so the name is sent only while set, else it would undo a colleague's.
  const nameDirty = useRef(false)

  // The editor's markdown when its content was last loaded or saved. The body is sent only when
  // it differs. The stored text is no baseline, since the editor's form of it is not byte-equal
  // and a rename that carried it would add a version. Neither is `onUpdate`, which a first focus
  // can fire through the trailing paragraph the editor appends. After a save rewrote chart lines
  // it holds the text as sent too, which a save queued meanwhile still carries.
  const savedMarkdown = useRef<string[]>([])

  const saveRef = useRef(save)
  saveRef.current = save

  // Hoisted above `send`, which disarms both on a conflict: a keystroke typed
  // while the losing save was in flight re-arms this debounce, and left alone
  // it would still fire after adoption, replaying the (already-overwritten)
  // editor content as a spurious save whose success path clears the very
  // stash the conflict just wrote.
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef(false)
  // An edit the last save failed to keep, cleared when a conflict adopts the server copy.
  const unsaved = useRef(false)

  // The markdown a save sends is a plain string snapshot, taken synchronously
  // when `flush` fires, never re-read from `editorRef` inside this async
  // function. Closing the tab destroys the editor in a sibling effect's
  // cleanup in the same synchronous pass that calls `flush`, so a snapshot
  // taken here, after that destroy has already happened, would read nothing.
  const send = useCallback(
    async (meta: ReportDocument, markdown: string, generation: number): Promise<void> => {
      if (generation !== conflictGen.current) {
        // A conflict adopted the server's copy after this save was queued but
        // before its turn came up. Drop it rather than send it, the stash and
        // the adopted content stay exactly as the conflict left them, and the
        // dropped edit is not a clean save, so the beat must not claim it is.
        setSaveError("This report changed elsewhere. A later edit was not saved.")
        unsaved.current = true
        markDirty({ kind: "report", reportId: meta.id, projectId: meta.project_id })
        return
      }
      try {
        // The token, read fresh here rather than off the `meta` this save was
        // queued with, this save sat behind another one in `chain`, and by
        // the time it actually runs that earlier save may have already
        // landed and moved `current.current.version` on. Sending the
        // stale, pre-queue token would 409 this save against the app's own
        // just-completed one and wipe whatever the user typed in between.
        const token = current.current?.version.number ?? meta.version.number
        const sentName = nameDirty.current ? (current.current?.name ?? meta.name) : undefined
        const body = savedMarkdown.current.includes(markdown) ? undefined : { markdown }
        const saved = await saveRef.current.mutateAsync({
          projectId: meta.project_id,
          id: meta.id,
          body: {
            kind: "report",
            version: token,
            autosave: true,
            ...(body && { body }),
            ...(sentName === undefined ? {} : { name: sentName }),
          },
        })
        savedMarkdown.current = [markdown]
        if (parked.current === markdown && isReportDocument(saved)) {
          parked.current = saved.body.markdown
          savedMarkdown.current.push(parked.current)
        }
        // Keep the local metadata and take the new token. A rename typed since stays pending.
        const latest = current.current
        if (latest && latest.id === saved.id) {
          // The stored body can differ from the sent one, a save rewrites chart lines.
          const stored = isReportDocument(saved) ? saved.body.markdown : markdown
          const liveEditor = editorRef.current
          if (body && liveEditor && !liveEditor.isDestroyed) {
            const unedited = editorMarkdown(liveEditor) === markdown
            adoptChartLines(liveEditor, markdown, stored)
            if (unedited) savedMarkdown.current.push(editorMarkdown(liveEditor))
          }
          if (sentName !== undefined && latest.name === sentName) nameDirty.current = false
          apply({
            ...latest,
            name: nameDirty.current ? latest.name : saved.name,
            version: saved.version,
            updated_at: saved.updated_at,
            ...(body && { body: { markdown: stored } }),
          })
        }
        setSaveError(null)
        if (!draftOpen.current) clearStash(meta.id)
        clearDirty({ kind: "report", reportId: meta.id, projectId: meta.project_id })
        unsaved.current = false
      } catch (thrown) {
        if (thrown instanceof DocumentConflictError && isReportDocument(thrown.current)) {
          conflictGen.current += 1
          unsaved.current = false
          const server = thrown.current
          nameDirty.current = false
          const latest = current.current
          // The edit that lost the race is not thrown away, it stashes exactly
          // like a failed save, so reopening the tab can still recover it. What
          // is on screen adopts the server's copy right away, so it never lags
          // behind what the server actually holds.
          // Read fresh, not the `markdown` this save was queued with: a
          // keystroke typed while the PUT above was in flight lives only in
          // the editor, and `setContent` below is about to overwrite it with
          // the server's copy, so it has to be captured before that happens.
          // A hidden or closed report has no live editor, its text is parked.
          const liveEditor = editorRef.current
          const currentMarkdown =
            liveEditor && !liveEditor.isDestroyed
              ? editorMarkdown(liveEditor)
              : (parked.current ?? markdown)
          // Disarm the debounce a keystroke during the in-flight save may
          // have re-armed: the editor content it would have sent is already
          // gone (folded into the stash above, then overwritten below), so
          // letting it fire would just replay the adopted copy as a save and
          // wipe this stash on its own success path.
          if (timer.current) {
            clearTimeout(timer.current)
            timer.current = null
          }
          pending.current = false
          if (latest) {
            stashDraft(meta.id, { markdown: currentMarkdown })
          }
          apply(server)
          if (parked.current !== null) {
            parked.current = server.body.markdown
            savedMarkdown.current = [parked.current]
          }
          clearAgentEdit(server.id)
          if (liveEditor && !liveEditor.isDestroyed) {
            endReplay(liveEditor)
            liveEditor.commands.setContent(server.body.markdown, {
              contentType: "markdown",
              emitUpdate: false,
            })
            savedMarkdown.current = [editorMarkdown(liveEditor)]
          }
          setSaveError(null)
          markDirty({ kind: "report", reportId: server.id, projectId: server.project_id })
          toast.warning("This report was changed elsewhere — reloaded the newer version.", {
            action: {
              label: "Copy my version",
              onClick: () => void copyToClipboard(currentMarkdown),
            },
          })
          return
        }
        // This branch runs even after the tab unmounted, which is what makes the
        // stash sufficient, every path that can lose edits comes through here.
        const message = thrown instanceof Error ? thrown.message : String(thrown)
        setSaveError(message)
        unsaved.current = true
        const latest = current.current
        if (latest) stashDraft(meta.id, { markdown })
        markDirty({ kind: "report", reportId: meta.id, projectId: meta.project_id })
        // The report's place in its project workspace, so the recovery works from
        // anywhere in the app.
        const target = tabHref({ kind: "report", reportId: meta.id, projectId: meta.project_id })
        // One id, so a burst of failing debounced saves updates a single toast. The
        // action is what makes a failure the user has already navigated away from
        // recoverable at all.
        toast.error(`Could not save report — ${message}`, {
          id: `report-save-${meta.id}`,
          action: { label: "Open report", onClick: () => navigate(target) },
        })
      }
    },
    [apply, navigate],
  )

  // One save at a time, so the next one always sees the token the last one got.
  // `timer`/`pending` are hoisted above `send`, declared with `saveRef` above.
  const chain = useRef<Promise<void>>(Promise.resolve())

  // A conflict's adopted copy counts as saved, a failed save or an edit typed meanwhile does not.
  const flush = useCallback((): Promise<boolean> => {
    // A save queued while waiting extends the chain, so wait until it stops growing.
    const settled = async () => {
      let seen: Promise<void>
      do {
        seen = chain.current
        await seen
      } while (chain.current !== seen)
      return !unsaved.current && !pending.current
    }
    if (!pending.current) return settled()
    pending.current = false
    if (timer.current) clearTimeout(timer.current)
    const meta = current.current
    const liveEditor = editorRef.current
    if (!meta?.id || !liveEditor) return settled()
    const markdown = editorMarkdown(liveEditor)
    const generation = conflictGen.current
    // `send` never throws, it catches everything itself, so `chain` never
    // rejects and a second, onRejected callback here would be dead code.
    chain.current = chain.current.then(() => send(meta, markdown, generation))
    return settled()
  }, [send])

  // Read by the beforeunload effect below, whose own dependency array can't
  // see `pending` (a ref) change on its own, bumping this state is what
  // makes that effect re-evaluate and arm the moment a save is pending,
  // rather than only once one has already failed.
  const [pendingTick, setPendingTick] = useState(0)

  const schedule = useCallback(() => {
    if (!current.current?.id) return
    // Only on the rising edge, every keystroke re-arms the debounce timer,
    // but re-rendering (and rebinding the beforeunload listener) for each one
    // would be wasted work the guard doesn't need.
    if (!pending.current) setPendingTick((t) => t + 1)
    pending.current = true
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(() => void flush(), SAVE_DEBOUNCE_MS)
  }, [flush])

  const patchMeta = useCallback(
    (fn: (report: ReportDocument) => ReportDocument) => {
      const prev = current.current
      if (!prev) return
      apply(fn(prev))
      schedule()
    },
    [apply, schedule],
  )

  const rename = useCallback(
    (name: string) => {
      nameDirty.current = true
      patchMeta((report) => ({ ...report, name }))
    },
    [patchMeta],
  )

  // Seed on arrival, by identity rather than by value, the server's own copy
  // of the report already being edited must not clobber the draft mid-edit.
  // Creation is deliberately its own effect, with no cleanup tied to
  // `[fetched]`, a save's `qc.setQueryData` hands `useReport` a new object
  // for the same report, and an effect's cleanup runs on every dependency
  // change, not only on unmount, a cleanup here would destroy a perfectly
  // live editor out from under the page on every successful save. Destruction
  // lives in the next effect instead, which depends on nothing and so only
  // ever runs once, on the real unmount.
  const seeded = useRef<string | null>(null)
  const reducedMotion = useReducedMotion()
  const reducedMotionRef = useRef(reducedMotion)
  // The last adoption that found no mark, played if its mark still comes.
  const unmarked = useRef<{ version: number; before: PMNode; after: PMNode } | null>(null)
  // Drops a mark made while the report was closed or hidden, declared before the adoption effect.
  useEffect(() => {
    unmarked.current = null
    if (reportId) clearAgentEdit(reportId)
  }, [reportId])
  const playEdit = useCallback((editor: Editor, before: PMNode) => {
    if (document.visibilityState !== "visible" || reducedMotionRef.current) return
    const plan = replayPlan(before, editor.state.doc)
    if (plan) startReplay(editor, plan)
  }, [])
  useEffect(
    () =>
      onAgentEdit((marked) => {
        const adopted = unmarked.current
        const live = editorRef.current
        if (marked !== reportId || !adopted || !live || live.isDestroyed) return
        if (!takeAgentEdit(marked, adopted.version)) return
        unmarked.current = null
        if (live.state.doc.eq(adopted.after)) playEdit(live, adopted.before)
      }),
    [reportId, playEdit],
  )
  // The exact `fetched` reference the seed effect (or a prior idle adoption)
  // has already consumed, so the idle-adoption effect below only ever acts
  // on a genuine *later* refetch, never on the object the seed pass itself
  // just handled.
  const handledFetch = useRef<ReportDocument | null>(null)
  const mount = useCallback(
    (doc: ReportDocument, markdown: string): Editor => {
      const created = newReportEditor({
        content: markdown,
        editable: canEdit(doc.effective_role),
        placeholder: PLACEHOLDER,
        slashMenu: true,
        atPicker: { getItems: () => atItemsRef.current },
        projectId: doc.project_id,
        getReportId: () => current.current?.id,
        onUpdate: () => schedule(),
      })
      editorRef.current = created
      setEditor(created)
      // jsdom cannot measure for simulated typing, so tests drive the editor's own API.
      if (import.meta.env.MODE === "test") {
        ;(globalThis as Record<string, unknown>).__reportEditor = created
      }
      return created
    },
    [schedule],
  )
  // Declared before the effects that write into the editor, which run after it on a re-show.
  useEffect(() => {
    if (parked.current === null || !current.current) return
    const created = mount(current.current, parked.current)
    // Saved text stays saved in the new editor's spelling of it.
    if (savedMarkdown.current.includes(parked.current))
      savedMarkdown.current.push(editorMarkdown(created))
    parked.current = null
  }, [mount])
  useEffect(() => {
    if (!fetched || seeded.current === fetched.id) return
    seeded.current = fetched.id

    // The fetched copy always seeds, a failed-save stash is only offered as a banner.
    apply(fetched)
    handledFetch.current = fetched
    const stashed = peekStash(fetched.id)
    if (stashed) {
      draftOpen.current = true
      setStashedMarkdown(stashed.markdown)
    }

    savedMarkdown.current = [editorMarkdown(mount(fetched, fetched.body.markdown))]
    // Runs once per report arrival (guarded by `seeded` above), not per render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetched])

  // Adopt a newer server copy that arrives idle — an assistant save invalidates
  // this report's query and the refetch lands here. Quieter than the conflict
  // path in `send`: no toast, no stash, no `conflictGen` bump, since nothing of
  // the user's was at risk. `emitUpdate: false` means `setContent` fires no
  // `onUpdate`, so this arms no save, exactly the "adoption arms no save"
  // requirement.
  //
  // Compared by "newer than", not merely "different from": `send`'s conflict
  // branch adopts the server's copy straight into `current.current` without
  // touching the `useReport` query cache, so right after a conflict `fetched`
  // (the cache, still holding what was on screen before the conflict) is
  // *older* than `current.current`, not equal to it. A plain inequality check
  // would read that as a fresher copy and clobber the just-adopted content
  // with what the conflict already superseded, the moment `save.isPending`
  // flips (it, not `fetched`, is what changed on this hook's own commit).
  // Version numbers only grow, so a plain number comparison orders them.
  //
  // Any save in progress or standing in error takes priority: the fetch is
  // simply ignored and the next save goes through the existing 409 path in
  // `send`, which stashes the user's edit and adopts the server copy with a
  // toast. The guard also makes this effect loop-safe: `apply(fetched)` sets
  // `current.current.version` to the token just adopted, so the identical
  // condition is false on the re-run this effect's own `apply` triggers.
  //
  // `handledFetch` skips the seed pass: the seed effect already adopted this
  // exact `fetched` reference, and a *later* refetch is a new object, so it
  // gets through. A stash that merely survives a resolved conflict (`send`'s
  // 409 branch clears `saveError` but leaves the stash until a later
  // successful save, an explicit discard, or deletion) does not block it.
  useEffect(() => {
    if (!fetched || seeded.current !== fetched.id) return
    if (fetched === handledFetch.current) return
    if (pending.current || save.isPending || saveError) return
    const held = current.current
    if (held && fetched.version.number === held.version.number) {
      // A rename adds no version, so take a colleague's name and keep the body.
      if (!nameDirty.current && fetched.name !== held.name) {
        handledFetch.current = fetched
        apply({ ...held, name: fetched.name })
      }
      return
    }
    if (!(fetched.version.number > (held?.version.number ?? 0))) return
    apply(fetched)
    handledFetch.current = fetched
    const liveEditor = editorRef.current
    if (liveEditor && !liveEditor.isDestroyed) {
      endReplay(liveEditor)
      const before = liveEditor.state.doc
      liveEditor.commands.setContent(fetched.body.markdown, {
        contentType: "markdown",
        emitUpdate: false,
      })
      savedMarkdown.current = [editorMarkdown(liveEditor)]
      // Taken on every arrival so a hidden or reduced-motion edit never plays later.
      if (takeAgentEdit(fetched.id, fetched.version.number)) {
        unmarked.current = null
        playEdit(liveEditor, before)
      } else {
        const after = liveEditor.state.doc
        unmarked.current = { version: fetched.version.number, before, after }
      }
    }
  }, [fetched, save.isPending, saveError, apply, playEdit])

  // Read through a ref by the adoption effect, so this effect ends a replay when the preference turns on.
  useEffect(() => {
    reducedMotionRef.current = reducedMotion
    const live = editorRef.current
    if (reducedMotion && live && !live.isDestroyed) endReplay(live)
  }, [reducedMotion])

  // The role can only be read once the report has loaded, keep the live
  // editor in step if a stale role were ever replaced by a fresher fetch.
  // `setEditable`'s second argument has to be false, left at its default it
  // emits its own `update` (regardless of whether editable actually changed),
  // which arms a save through the exact same `onUpdate` a keystroke does,
  // and since every successful save's own `apply()` changes `meta`, that
  // save would re-run this effect, which would emit again, forever. A viewer
  // would 403 in the same loop, permanently stuck dirty.
  useEffect(() => {
    if (!meta) return
    editorRef.current?.setEditable(canEdit(meta.effective_role), false)
  }, [meta])

  // The tab pill renames through this editor, only while the user may edit.
  const renamerId = meta?.id
  const editable = meta ? canEdit(meta.effective_role) : false
  useEffect(
    () => (renamerId && editable ? registerReportRenamer(renamerId, rename) : undefined),
    [renamerId, editable, rename],
  )

  // Closing the tab right after an edit must not drop the debounced save.
  // Declared (and so cleaned up) before the destroy effect below, React runs
  // cleanups in declaration order, and this one has to read the editor while
  // it is still alive.
  useEffect(
    () => () => {
      void flush()
    },
    [flush],
  )

  useEffect(
    () => () => {
      const live = editorRef.current
      if (!live) return
      parked.current = editorMarkdown(live)
      live.destroy()
      editorRef.current = null
      // A destroyed editor has no storage, so nothing may render with it.
      setEditor(null)
      if (import.meta.env.MODE === "test") {
        delete (globalThis as Record<string, unknown>).__reportEditor
      }
    },
    [],
  )

  // A reload or a close cannot wait for the debounce, and a failed save leaves
  // work that exists nowhere else. Warn rather than lose it silently. Also
  // arms while a save is merely pending (not yet failed, or not yet sent at
  // all), `pendingTick` is what makes this effect re-run for that, since
  // `pending` itself is a ref the dependency array can't see change.
  useEffect(() => {
    if (saveState !== "error" && !pending.current) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      void flush()
      e.preventDefault()
    }
    window.addEventListener("beforeunload", onBeforeUnload)
    return () => window.removeEventListener("beforeunload", onBeforeUnload)
  }, [saveState, flush, pendingTick])

  const restoreDraft = useCallback(() => {
    const id = current.current?.id
    const liveEditor = editorRef.current
    // Apply the draft the banner offered, not whatever the stash holds now.
    if (stashedMarkdown !== null && liveEditor && !liveEditor.isDestroyed) {
      // emitUpdate arms the debounced save, which runs under the fetched token.
      liveEditor.commands.setContent(stashedMarkdown, { contentType: "markdown", emitUpdate: true })
    }
    if (id) clearStash(id)
    draftOpen.current = false
    setStashedMarkdown(null)
  }, [stashedMarkdown])

  const discardDraft = useCallback(() => {
    const id = current.current?.id
    if (id) clearStash(id)
    draftOpen.current = false
    setStashedMarkdown(null)
  }, [])

  const draft =
    stashedMarkdown === null
      ? null
      : { markdown: stashedMarkdown, restore: restoreDraft, discard: discardDraft }

  const retry = useCallback(() => {
    pending.current = true
    void flush()
  }, [flush])

  return { report: meta, editor, saveState, saveError, retry, rename, flush, draft }
}
