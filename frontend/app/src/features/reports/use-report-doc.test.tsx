/**
 * The draft's saving policy, debounced, flushed on unmount, losing gracefully
 * (with the loser stashed) to whoever saved first, and restoring a stash on
 * the next mount. None of that is visible to tsc, and all of it is what
 * stands between an edit and the edit being kept. ProseMirror measures the
 * DOM, which jsdom does not do, so edits go through the editor's own
 * transaction API rather than simulated typing.
 */
import { act, renderHook, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { isDirtyKey, useLayoutStore } from "@/workspace"
import { clearStash, peekStash, stashDraft } from "./drafts"
import {
  renderAppHook,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import type { ReportDocument } from "@/lib/api/types"
import { reportDoc } from "@/test/fixtures/documents"
import { documentKeys } from "@/lib/api/queries"
import { REPORT_KIND } from "./kind"
import { clearAgentEdit, markAgentEdit, takeAgentEdit } from "@/lib/report-edits"
import { useReportDoc } from "./use-report-doc"
import { editorMarkdown } from "./doc/editor"

const DESC = { kind: "report", reportId: "r1", projectId: "p1" } as const

Range.prototype.getClientRects = () =>
  ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const report = (
  partial: Partial<Omit<ReportDocument, "body" | "version">> & {
    markdown?: string
    version?: number
  } = {},
): ReportDocument =>
  reportDoc({ name: "Overview", slug: "overview", markdown: "Body.", ...partial })

function setup(reportId = "r1") {
  const client = testQueryClient()
  return renderAppHook(() => useReportDoc("p1", reportId), { stub: http, client })
}

const puts = () => http.requests.filter((r) => r.method === "PUT")

/** Appends text at the end of the document through a real transaction, so
 *  onUpdate (and the debounce it arms) fires the same way a keystroke would. */
const type = (result: { current: ReturnType<typeof useReportDoc> }, text: string) =>
  act(() => {
    result.current.editor!.chain().focus("end").insertContent(text).run()
  })

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  http = stubFetch()
  // The `@` picker's lists load beside the report; empty ones keep them out of the way.
  http.route("/api/v1/runs/", { data: [], meta: { total: 0, count: 0, offset: 0, limit: 500 } })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p1/documents", [])
  // Both outlive a single hook by design, so they have to be reset between tests.
  clearStash("r1")
  // Dirty state only exists for an open tab.
  useLayoutStore.setState(useLayoutStore.getInitialState())
  useLayoutStore.getState().setActiveProject("p1")
  useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
})

/** GET body for the hand-rolled fetch mocks: the report, or an empty list for the `@` picker's reads. */
function getBody(url: string): unknown {
  const path = new URL(url).pathname
  if (path === "/api/v1/runs/")
    return { data: [], meta: { total: 0, count: 0, offset: 0, limit: 500 } }
  if (path.endsWith("/networks")) return { data: [] }
  if (path === "/api/v1/projects/p1/documents") return []
  return report()
}

const isDirty = () => isDirtyKey("report:r1")

describe("useReportDoc", () => {
  it("stays idle with no edits — an open tab issues no save", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Several debounce beats, not just one, a save that re-arms itself
    // (e.g. from `setEditable` emitting its own update) would show up here.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })

    expect(puts()).toHaveLength(0)
  })

  it("a viewer issues no save and never marks the tab dirty", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ effective_role: "viewer" }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Queued only now, the initial mount's own GET must not steal a reply
    // meant for a save. Consumed only if something spuriously saves anyway,
    // a real server would refuse a viewer's write.
    http.reply({ detail: "Forbidden" }, 403)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })

    expect(puts()).toHaveLength(0)
    expect(isDirty()).toBe(false)
  })

  it("debounces a burst of edits into one save", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    type(result, " Second.")

    expect(puts()).toHaveLength(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(1)
    expect(puts()[0]).toMatchObject({
      path: "/api/v1/projects/p1/documents/r1",
      body: { version: 1 },
    })
    const body = (puts()[0].body as { body: { markdown: string } }).body
    expect(body.markdown).toContain("First.")
    expect(body.markdown).toContain("Second.")
  })

  it("takes the server's new token, so the next save is not stale", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    // Queued only now, the initial mount's own GET must not steal a reply
    // meant for the save.
    http.reply(report({ version: 2 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.version.number).toBe(2))

    http.reply(report({ version: 3 }))
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[1].body).toMatchObject({ version: 2 })
  })

  it("keeps a queued save's token in step with the one that lands first", async () => {
    // A custom fetch mock, not the shared stub, this needs a first PUT whose
    // response resolves on command, so a second edit can be made, and its
    // own save queued, while the first is still in flight.
    const putBodies: unknown[] = []
    let resolveFirstPut!: (response: Response) => void
    const firstPutGate = new Promise<Response>((resolve) => {
      resolveFirstPut = resolve
    })
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "content-type": "application/json" },
      })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        const text = await request.clone().text()
        const body = text ? JSON.parse(text) : null
        putBodies.push(body)
        if (putBodies.length === 1) return firstPutGate
        return json(report({ version: (body as { version: number }).version + 1 }))
      }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // A second edit while the first save is still in flight, its own save
    // is queued behind the first, not sent yet.
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(putBodies).toHaveLength(1)

    // The first save lands with a fresh token.
    await act(async () => {
      resolveFirstPut(json(report({ version: 2 })))
    })

    // The queued save must read that fresh token at send time, not the one
    // it captured before the first save landed, otherwise it 409s against
    // the app's own just-completed save and wipes the second edit.
    await waitFor(() => expect(putBodies).toHaveLength(2))
    expect(putBodies[1]).toMatchObject({ version: 2 })
  })

  it("aborts a save queued behind a conflict instead of silently overwriting the adopted version", async () => {
    // Same custom fetch mock as above, a first PUT that resolves on command,
    // so a second edit's save is genuinely queued (not yet sent) when the
    // first one's answer arrives.
    const putBodies: unknown[] = []
    let resolveFirstPut!: (response: Response) => void
    const firstPutGate = new Promise<Response>((resolve) => {
      resolveFirstPut = resolve
    })
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        const text = await request.clone().text()
        const body = text ? JSON.parse(text) : null
        putBodies.push(body)
        if (putBodies.length === 1) return firstPutGate
        // Reaching the network at all is the bug, this PUT would carry the
        // stale pre-conflict markdown, silently overwriting what the app
        // just adopted from the co-author who saved first.
        return json(report({ version: 999 }))
      }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // A second edit while the first save is still in flight, its own save
    // is queued behind the first, not sent yet.
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(putBodies).toHaveLength(1)

    // The first save 409s, a co-author saved first.
    const theirs = report({ markdown: "Theirs.", version: 6 })
    await act(async () => {
      resolveFirstPut(
        json({ detail: "This report changed since you opened it.", document: theirs }, 409),
      )
    })
    await waitFor(() => expect(result.current.report?.body.markdown).toBe("Theirs."))

    // The queued second save must never reach the network at all.
    expect(putBodies).toHaveLength(1)
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Second.")
    // The stash the conflict wrote must survive, a successful queued save
    // would otherwise clear it along with the edit it protects.
    expect(peekStash("r1")).toBeTruthy()
    // Dropping a queued edit is not a clean save, the beat must say so.
    expect(result.current.saveState).not.toBe("saved")
  })

  it.each([
    ["the report stays open", false],
    ["the report is closed before it answers", true],
  ])(
    "stashes edits typed while the in-flight save's PUT is still pending, not just the pre-flush snapshot, and never re-arms after adoption, when %s",
    async (_, closed) => {
      // A custom fetch mock, not the shared stub, this needs the first PUT's
      // response to resolve on command, so a second edit can land in the live
      // editor while that PUT is still outstanding. A second PUT, if one were
      // ever sent, gets a distinct, recognizable response — reaching the
      // network at all is the bug.
      const putBodies: unknown[] = []
      let resolveFirstPut!: (response: Response) => void
      const firstPutGate = new Promise<Response>((resolve) => {
        resolveFirstPut = resolve
      })
      const json = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { "content-type": "application/json" },
        })
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: Request | string, init?: RequestInit) => {
          const request = typeof input === "string" ? new Request(input, init) : input
          if (request.method !== "PUT") return json(getBody(request.url))
          const text = await request.clone().text()
          putBodies.push(text ? JSON.parse(text) : null)
          if (putBodies.length === 1) return firstPutGate
          return json(report({ version: 999 }))
        }),
      )

      const { result, unmount } = setup()
      await waitFor(() => expect(result.current.editor).toBeTruthy())

      type(result, " First.")
      await act(async () => {
        await vi.advanceTimersByTimeAsync(900)
      })
      await waitFor(() => expect(putBodies).toHaveLength(1))

      // Typed while the PUT above is still in flight — not yet sent anywhere,
      // since the debounce for this edit hasn't fired, but it does re-arm the
      // debounce timer.
      type(result, " Second.")
      if (closed) unmount()

      // The in-flight save 409s, a co-author saved first.
      const theirs = report({ markdown: "Theirs.", version: 6 })
      await act(async () => {
        resolveFirstPut(
          json({ detail: "This report changed since you opened it.", document: theirs }, 409),
        )
      })
      await waitFor(() => expect(peekStash("r1")).toBeTruthy())
      if (!closed) expect(result.current.report?.body.markdown).toBe("Theirs.")

      // The stash must hold both edits — the debounce snapshot captured before
      // the PUT was sent, plus whatever was typed while it was still pending.
      const stash = peekStash("r1")
      expect(stash?.markdown).toContain("First.")
      expect(stash?.markdown).toContain("Second.")

      // The debounce armed by "Second." must not survive the adoption: past
      // its 800ms, no further PUT lands and the stash the conflict just wrote
      // is still intact, not wiped by a spurious save's own success path.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(900)
      })
      expect(putBodies).toHaveLength(1)
      expect(peekStash("r1")?.markdown).toContain("Second.")
    },
  )

  it("ignores an interleaved refetch while a save is pending, then still 409s to the existing conflict path", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // A save is queued (debounced, not yet sent) when a refetch — the
    // assistant saving elsewhere — lands with genuinely newer content.
    type(result, " Mine.")
    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From elsewhere.", version: 5 }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("r1") })
    })

    // The pending save takes priority: the refetch is ignored entirely.
    expect(result.current.editor?.getText()).toContain("Mine.")
    expect(result.current.editor?.getText()).not.toContain("From elsewhere.")
    expect(result.current.report?.version.number).toBe(1)

    // The pending save then flushes, based on the pre-refetch token, and 409s —
    // a co-author (not the assistant) actually saved first.
    const theirs = report({ markdown: "Theirs.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.body.markdown).toBe("Theirs."))
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.editor?.getText()).not.toContain("From elsewhere.")
    expect(peekStash("r1")?.markdown).toContain("Mine.")
    expect(peekStash("r1")?.markdown).not.toContain("From elsewhere.")
  })

  it("treats a report's own save response as a no-op — it does not re-set the editor a second time", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    const setContent = vi.spyOn(result.current.editor!.commands, "setContent")
    type(result, " Mine.")
    http.reply(report({ markdown: " Mine.\nBody.", version: 4 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    await waitFor(() => expect(result.current.report?.version.number).toBe(4))

    // The success path's own `useSaveReport.onSuccess` (`setQueryData`) hands
    // `useReport` a refetch carrying the exact token `apply` just set. The
    // idle-adoption effect must read that as a no-op, not call `setContent` a
    // second time.
    expect(setContent).not.toHaveBeenCalled()
  })

  it("flushes a pending save when the tab closes", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, unmount } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Unmounted.")
    expect(puts()).toHaveLength(0)

    unmount()
    await vi.waitFor(() => expect(puts()).toHaveLength(1))
  })

  it("adopts the newer version when someone else saved first, and stashes the local edit", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: "Theirs.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.report?.body.markdown).toBe("Theirs."))
    expect(result.current.editor?.getText()).toContain("Theirs.")
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.saveState).toBe("saved")
    expect(toasts()).toEqual([
      expect.objectContaining({ kind: "warning", action: "Copy my version" }),
    ])
    expect(peekStash("r1")?.markdown).toContain("Mine.")
  })

  it("flush resolves true after a conflict adopted the server copy, and false while an edit is unsaved", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: "Theirs.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.body.markdown).toBe("Theirs."))

    // Nothing typed since: the adopted copy is saved, so a restore may go ahead.
    await expect(result.current.flush()).resolves.toBe(true)

    // An edit that fails to save stays unsaved and blocks it.
    type(result, " Again.")
    http.reply({ detail: "boom" }, 500)
    await expect(result.current.flush()).resolves.toBe(false)
  })

  it("flush does not resolve while a later edit is still being saved", async () => {
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), {
        status,
        headers: { "content-type": "application/json" },
      })
    let releaseFirst!: (response: Response) => void
    const firstGate = new Promise<Response>((resolve) => {
      releaseFirst = resolve
    })
    let puts = 0
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") return json(getBody(request.url))
        puts += 1
        if (puts === 1) return firstGate
        return json({ detail: "boom" }, 500)
      }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " First.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(puts).toBe(1))

    // Nothing pending, the first save in flight: flush waits for it.
    const flushed = result.current.flush()
    // A later edit queues behind it, and its save fails.
    type(result, " Second.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    releaseFirst(json(report({ version: 2 })))

    await expect(flushed).resolves.toBe(false)
  })

  it("stashes the losing edit with the server's own token, so a restored draft can actually save", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const first = setup()
    await waitFor(() => expect(first.result.current.editor).toBeTruthy())

    type(first.result, " Mine.")
    const theirs = report({ markdown: "Theirs.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(first.result.current.report?.body.markdown).toBe("Theirs."))

    first.unmount()

    // Reopen, the server now describes the adopted version, and the stash
    // (still holding `Mine.`) is offered as a draft to restore.
    http.route("/api/v1/projects/p1/documents/r1", theirs)
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    expect(result.current.editor?.getText()).toContain("Theirs.")
    act(() => result.current.draft?.restore())
    expect(result.current.editor?.getText()).toContain("Mine.")

    http.reply(report({ markdown: "Mine. More.", version: 7 }))
    act(() => result.current.editor!.chain().focus("end").insertContent(" More.").run())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    // The save from the restored draft is based on the server's current version.
    expect(puts().at(-1)!.body).toMatchObject({ version: 6 })
    expect(result.current.report?.version.number).toBe(7)
  })

  it("reports a failed save rather than pretending it landed", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    http.reply({ detail: "Report not found" }, 404)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    await waitFor(() => expect(result.current.saveState).toBe("error"))
    // `Not saved` with no reason leaves the user guessing, so the reason is kept.
    expect(result.current.saveError).toBe("Report not found")
    expect(toasts().map((t) => t.kind)).toContain("error")
    // And the tab now holds work that exists nowhere else, so closing it must ask.
    expect(isDirty()).toBe(true)
  })

  it("retries the failed save on demand", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    http.reply({ detail: "The server had a problem." }, 500)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.saveState).toBe("error"))

    // The next PUT gets the default 200 from the stub.
    await act(async () => {
      result.current.retry()
      await vi.advanceTimersByTimeAsync(100)
    })

    await waitFor(() => expect(result.current.saveState).toBe("saved"))
    expect(result.current.saveError).toBeNull()
    expect(puts()).toHaveLength(2)
    expect(isDirty()).toBe(false)
  })

  it("offers a stashed edit as a draft when the report is opened again", async () => {
    // Report tabs unmount on a plain tab switch, so without this the edits
    // would be gone as soon as the user looked at something else.
    http.route("/api/v1/projects/p1/documents/r1", report())
    const first = setup()
    await waitFor(() => expect(first.result.current.editor).toBeTruthy())

    type(first.result, " Mine.")
    http.reply({ detail: "Report not found" }, 404)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(first.result.current.saveState).toBe("error"))
    first.unmount()

    // The server still describes the report without the edit, as it would.
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    expect(result.current.editor?.getText()).not.toContain("Mine.")
    expect(result.current.draft?.markdown).toContain("Mine.")
  })

  it("arms the beforeunload guard while a save is merely pending, not only once one has failed", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    // Still inside the 800ms debounce window, nothing has failed, nothing
    // has even been sent yet.
    type(result, " Mid-debounce.")
    const event = new Event("beforeunload", { cancelable: true })
    window.dispatchEvent(event)

    expect(event.defaultPrevented).toBe(true)
  })

  it("adopts a refetch's newer content while idle and arms no save", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From the assistant.", version: 7 }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("r1") })
    })

    await waitFor(() => expect(result.current.editor?.getText()).toContain("From the assistant."))
    expect(result.current.report?.version.number).toBe(7)
    expect(result.current.saveState).toBe("saved")

    // No further debounce beat should fire a save — adoption must arm none.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(puts()).toHaveLength(0)
  })

  it("takes a colleague's rename from a refetch at the same version, body untouched", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    const body = result.current.editor?.getText()

    http.route("/api/v1/projects/p1/documents/r1", report({ name: "Renamed by a colleague" }))
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("r1") })
    })

    await waitFor(() => expect(result.current.report?.name).toBe("Renamed by a colleague"))
    expect(result.current.editor?.getText()).toBe(body)
    expect(result.current.saveState).toBe("saved")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(puts()).toHaveLength(0)
  })

  it("seeds the fetched copy on remount and offers the stash as a draft", async () => {
    stashDraft("r1", { markdown: "Mine, unsaved." })
    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From elsewhere, twice.", version: 7 }),
    )

    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    expect(result.current.editor?.getText()).toContain("From elsewhere, twice.")
    expect(result.current.editor?.getText()).not.toContain("Mine, unsaved.")
    expect(result.current.draft?.markdown).toBe("Mine, unsaved.")
    expect(puts()).toHaveLength(0)
  })

  it("restores the draft into the editor and saves it under the fetched token", async () => {
    stashDraft("r1", { markdown: "Mine, unsaved." })
    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From elsewhere.", version: 7 }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    http.reply(report({ markdown: "Mine, unsaved.", version: 8 }))
    await act(async () => {
      result.current.draft?.restore()
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.editor?.getText()).toContain("Mine, unsaved.")
    expect(result.current.draft).toBeNull()
    expect(peekStash("r1")).toBeUndefined()
    expect(puts()).toHaveLength(1)
    expect(JSON.stringify(puts()[0])).toContain('"version":7')
  })

  it("restores the banner's draft even after the stash was overwritten", async () => {
    stashDraft("r1", { markdown: "Mine, unsaved." })
    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From elsewhere.", version: 7 }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    // A later failed save overwrites the stash while the banner is showing.
    stashDraft("r1", { markdown: "Overwritten." })
    http.reply(report({ markdown: "Mine, unsaved.", version: 8 }))
    await act(async () => {
      result.current.draft?.restore()
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.editor?.getText()).toContain("Mine, unsaved.")
    expect(result.current.editor?.getText()).not.toContain("Overwritten.")
  })

  it("discards the draft and clears the stash", async () => {
    stashDraft("r1", { markdown: "Mine, unsaved." })
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    act(() => result.current.draft?.discard())

    expect(result.current.draft).toBeNull()
    expect(peekStash("r1")).toBeUndefined()
  })

  it("adopts a later refetch that arrives after a resolved conflict", async () => {
    // A conflict resolves (stash written, saveError cleared, editor holding
    // the server's copy) and the tab stays mounted. The stash survives the
    // resolution — it is only cleared by a later successful save, an
    // explicit discard, or deletion — so a subsequent assistant push must
    // still be adopted, not blocked by the mere presence of that stash.
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: "Theirs.", version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.body.markdown).toBe("Theirs."))
    expect(result.current.saveState).toBe("saved")
    expect(peekStash("r1")).toBeTruthy()

    // A later assistant push lands with a newer token while the stash from
    // the resolved conflict is still sitting there.
    http.route(
      "/api/v1/projects/p1/documents/r1",
      report({ markdown: "From the assistant, later.", version: 9 }),
    )
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("r1") })
    })

    await waitFor(() =>
      expect(result.current.editor?.getText()).toContain("From the assistant, later."),
    )
    expect(result.current.editor?.getText()).not.toContain("Theirs.")
    expect(result.current.report?.version.number).toBe(9)
  })

  it("renames through the same debounced save", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    http.reply(report({ name: "Renamed" }))
    act(() => result.current.rename("Renamed"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(result.current.report?.name).toBe("Renamed")
    expect(puts()[0].body).toMatchObject({ name: "Renamed" })
  })

  it("sends no body with a rename alone, since the editor's text differs from the stored one", async () => {
    const markdown = "* wind\n* solar\n\n| Carrier | Cost |\n|---|---|\n| wind | 1 |\n"
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    act(() => result.current.rename("Renamed"))
    // Enter in the title focuses the body, which appends a paragraph after the table.
    act(() => void result.current.editor!.commands.focus("start"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(1)
    expect(puts()[0].body).not.toHaveProperty("body")
  })

  it("sends the body of a failed save again with a later rename", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " More.")
    http.reply({ detail: "Down" }, 500)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    act(() => result.current.rename("Renamed"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[1].body).toMatchObject({ name: "Renamed", body: { markdown: "Body. More." } })
  })

  it("sends no name on an autosave, so a colleague's rename survives and shows", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " More.")
    http.reply(report({ name: "Renamed by a colleague", markdown: "Body. More.", version: 2 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    const body = puts()[0].body as Record<string, unknown>
    expect(body).toMatchObject({ kind: "report", version: 1, autosave: true })
    expect(body).not.toHaveProperty("name")
    await waitFor(() => expect(result.current.report?.name).toBe("Renamed by a colleague"))
  })

  it("sends the name once, with the save that carries a rename", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    http.reply(report({ name: "Mine", version: 1 }))
    act(() => result.current.rename("Mine"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    type(result, " More.")
    http.reply(report({ name: "Mine", markdown: "Body. More.", version: 2 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[0].body).toMatchObject({ name: "Mine" })
    expect(puts()[1].body).not.toHaveProperty("name")
  })
  it("exposes its rename to the tab pill while mounted, so the palette's Rename lands", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    const { result, unmount } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    const { result: pill } = renderHook(() => REPORT_KIND.useRename!(DESC))
    await waitFor(() => expect(pill.current).toBeTypeOf("function"))

    http.reply(report({ name: "Via pill" }))
    act(() => pill.current!("Via pill"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    expect(puts()[0].body).toMatchObject({ name: "Via pill" })

    unmount()
    expect(pill.current).toBeNull()
  })

  it("offers no tab rename to a viewer", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ effective_role: "viewer" }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    const { result: pill } = renderHook(() => REPORT_KIND.useRename!(DESC))
    expect(pill.current).toBeNull()
  })
})

describe("useReportDoc a body that fails to parse", () => {
  const broken = `${">".repeat(2000)}\n\n\n\nafter\n`
  const path = "/api/v1/projects/p1/documents/r1"
  const shown = (result: { current: ReturnType<typeof useReportDoc> }) =>
    editorMarkdown(result.current.editor!)
  const idle = () =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })

  beforeEach(() => {
    vi.spyOn(console, "warn").mockImplementation(() => {})
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it("opens as source and arms no save", async () => {
    http.route(path, report({ markdown: broken }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    expect(shown(result)).toBe(broken)
    await idle()
    expect(puts()).toHaveLength(0)
  })

  it("is adopted from a refetch as source and arms no save", async () => {
    http.route(path, report())
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    http.route(path, report({ markdown: broken, version: 7 }))
    await act(async () => {
      await client.refetchQueries({ queryKey: documentKeys.detail("r1") })
    })

    await waitFor(() => expect(shown(result)).toBe(broken))
    await idle()
    expect(puts()).toHaveLength(0)
  })

  it("is adopted after a conflict as source and arms no further save", async () => {
    http.route(path, report())
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())

    type(result, " Mine.")
    const theirs = report({ markdown: broken, version: 6 })
    http.reply({ detail: "This report changed since you opened it.", document: theirs }, 409)
    await idle()

    await waitFor(() => expect(shown(result)).toBe(broken))
    await idle()
    expect(puts()).toHaveLength(1)
    expect(peekStash("r1")?.markdown).toContain("Mine.")
  })

  it("is restored from a draft as source and saved unchanged", async () => {
    stashDraft("r1", { markdown: broken })
    http.route(path, report({ version: 7 }))
    const { result } = setup()
    await waitFor(() => expect(result.current.draft).toBeTruthy())

    http.reply(report({ markdown: broken, version: 8 }))
    await act(async () => {
      result.current.draft?.restore()
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(shown(result)).toBe(broken)
    expect(result.current.draft).toBeNull()
    expect(puts()).toHaveLength(1)
    expect(puts()[0]).toMatchObject({ body: { version: 7, body: { markdown: broken } } })
  })
})

describe("useReportDoc chart lines", () => {
  const inline = `::chart{source="statistics" form="bar" networks='["a.record"]'}`
  const cited = (n: number) =>
    `::chart{address="chart:00000000-0000-4000-8000-00000000000${n}" id="0000000${n}"}`

  const saveAfterTyping = async (markdown: string, stored: string) => {
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown }))
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    type(result, " More.")
    http.reply(report({ markdown: stored, version: 2 }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.version.number).toBe(2))
    return result
  }
  const sent = () => (puts()[0].body as { body: { markdown: string } }).body.markdown

  it("an inline line becomes a citation after save, with no second save", async () => {
    const stored = `${cited(1)}\n\nBody. More.`
    const result = await saveAfterTyping(`${inline}\n\nBody.`, stored)

    expect(sent()).toBe(`${inline}\n\nBody. More.`)
    expect(editorMarkdown(result.current.editor!)).toBe(stored)
    expect(result.current.report?.body.markdown).toBe(stored)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(puts()).toHaveLength(1)

    // The update is no undo step, so undo takes back the typing and keeps the citation.
    act(() => {
      result.current.editor!.commands.undo()
    })
    expect(editorMarkdown(result.current.editor!)).toBe(`${cited(1)}\n\nBody.`)
  })

  it("sends no body with a rename after a save rewrote a chart line", async () => {
    const result = await saveAfterTyping(`${inline}\n\nBody.`, `${cited(1)}\n\nBody. More.`)

    act(() => result.current.rename("Renamed"))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })

    expect(puts()).toHaveLength(2)
    expect(puts()[1].body).toMatchObject({ name: "Renamed" })
    expect(puts()[1].body).not.toHaveProperty("body")
  })

  it("pairs like lines in order, in a row too, past one quoted in a code block", async () => {
    const quoted = "```\n" + inline + "\n```"
    const row = (...lines: string[]) => `:::row\n\n${lines.join("\n\n")}\n\n:::`
    const stored = `${quoted}\n\n${cited(1)}\n\n${row(cited(2), "Side.")}\n\nBody. More.`
    const result = await saveAfterTyping(
      `${quoted}\n\n${inline}\n\n${row(inline, "Side.")}\n\nBody.`,
      stored,
    )

    expect(editorMarkdown(result.current.editor!)).toBe(stored)
  })

  it("a chart edited while saving keeps the local edit", async () => {
    const markdown = `${inline}\n\n${inline}\n\nBody.`
    const putBodies: { body: { markdown: string } }[] = []
    let answer!: (response: Response) => void
    const gate = new Promise<Response>((resolve) => {
      answer = resolve
    })
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } })
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: Request | string, init?: RequestInit) => {
        const request = typeof input === "string" ? new Request(input, init) : input
        if (request.method !== "PUT") {
          const path = new URL(request.url).pathname
          return json(path.endsWith("/r1") ? report({ markdown }) : getBody(request.url))
        }
        putBodies.push(await request.clone().json())
        return putBodies.length === 1 ? gate : json(report({ version: 3 }))
      }),
    )
    const { result } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    type(result, " More.")
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(1))

    // The second chart, one position after the first.
    act(() => {
      result.current.editor!.commands.command(({ tr }) => {
        tr.setNodeAttribute(1, "title", "Mine")
        return true
      })
    })
    await act(async () => {
      answer(json(report({ markdown: `${cited(1)}\n\n${cited(2)}\n\nBody. More.`, version: 2 })))
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(putBodies).toHaveLength(2))

    const edited = `::chart{source="statistics" form="bar" networks='["a.record"]' title="Mine"}`
    expect(putBodies[1].body.markdown).toBe(`${cited(1)}\n\n${edited}\n\nBody. More.`)
  })
})

describe("useReportDoc agent caret", () => {
  const OLD = "Cost is low today. Next is fine."
  const NEW = "Cost is high today. Next is fine."
  const V1 = 2
  const V2 = 3
  const caret = (r: { current: ReturnType<typeof useReportDoc> }) =>
    r.current.editor!.view.dom.querySelectorAll("[class*='agent-caret']")

  const open = async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown: OLD }))
    const out = setup()
    await waitFor(() => expect(out.result.current.editor).toBeTruthy())
    return out
  }
  const arrive = async (
    client: ReturnType<typeof testQueryClient>,
    markdown: string,
    version: number,
  ) => {
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown, version }))
    await act(async () => {
      await client.refetchQueries({ queryKey: ["document", "r1"] })
    })
  }
  const reduceMotion = (reduce: boolean) =>
    vi.spyOn(window, "matchMedia").mockImplementation(
      (query: string) =>
        ({
          matches: reduce,
          media: query,
          addEventListener: () => {},
          removeEventListener: () => {},
        }) as unknown as MediaQueryList,
    )

  beforeEach(() => {
    clearAgentEdit("r1")
  })

  it("sets the whole new text at once while the caret shows, and saves nothing", async () => {
    const { result, client } = await open()
    markAgentEdit("r1", V1)
    await arrive(client, NEW, V1)

    await waitFor(() => expect(result.current.editor?.getText()).toContain("Cost is high today."))
    expect(caret(result).length).toBeGreaterThan(0)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000)
    })
    expect(puts()).toHaveLength(0)
    expect(caret(result)).toHaveLength(0)
  })

  it("shows no caret for a reload without a mark", async () => {
    const { result, client } = await open()
    await arrive(client, NEW, V1)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
    expect(caret(result)).toHaveLength(0)
  })

  it("shows no caret for a mark of another version", async () => {
    const { result, client } = await open()
    markAgentEdit("r1", V2)
    await arrive(client, NEW, V1)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
    expect(caret(result)).toHaveLength(0)
  })

  it("plays an edit whose mark arrives after its text was adopted", async () => {
    const { result, client } = await open()
    markAgentEdit("r1", V1)
    await arrive(client, NEW, V2)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
    expect(caret(result)).toHaveLength(0)

    act(() => markAgentEdit("r1", V2))

    expect(caret(result).length).toBeGreaterThan(0)
    expect(takeAgentEdit("r1", V2)).toBe(false)
  })

  it("plays no late mark once the user has typed", async () => {
    const { result, client } = await open()
    await arrive(client, NEW, V1)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
    type(result, " Mine.")
    act(() => markAgentEdit("r1", V1))
    expect(caret(result)).toHaveLength(0)
  })

  it("shows no caret for a whole-document rewrite", async () => {
    const { result, client } = await open()
    markAgentEdit("r1", V1)
    await arrive(client, "Completely different words here.", V1)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("Completely"))
    expect(caret(result)).toHaveLength(0)
  })

  it("shows no caret while the user's own edit is pending", async () => {
    const { result, client } = await open()
    type(result, " Mine.")
    markAgentEdit("r1", V1)
    await arrive(client, NEW, V1)
    expect(caret(result)).toHaveLength(0)
  })

  it("shows no caret for a conflict adoption and spends the mark", async () => {
    const { result } = await open()
    type(result, " Mine.")
    markAgentEdit("r1", V1)
    http.reply({ detail: "changed", document: report({ markdown: NEW, version: V1 }) }, 409)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(900)
    })
    await waitFor(() => expect(result.current.report?.body.markdown).toBe(NEW))
    expect(caret(result)).toHaveLength(0)
    expect(takeAgentEdit("r1", V1)).toBe(false)
  })

  it("shows no caret under reduced motion", async () => {
    const spy = reduceMotion(true)
    try {
      const { result, client } = await open()
      markAgentEdit("r1", V1)
      await arrive(client, NEW, V1)
      await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
      expect(caret(result)).toHaveLength(0)
    } finally {
      spy.mockRestore()
    }
  })

  it("shows no caret for a report opened after the edit", async () => {
    markAgentEdit("r1", V1)
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown: OLD }))
    const { result, client } = setup()
    await waitFor(() => expect(result.current.editor).toBeTruthy())
    await arrive(client, NEW, V1)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("high"))
    expect(caret(result)).toHaveLength(0)
  })

  it("ends both of two edits in one turn on the newest text", async () => {
    const { result, client } = await open()
    markAgentEdit("r1", V1)
    await arrive(client, NEW, V1)
    markAgentEdit("r1", V2)
    await arrive(client, "Cost is higher today. Next is fine.", V2)
    await waitFor(() => expect(result.current.editor?.getText()).toContain("Cost is higher today."))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500)
    })
    expect(result.current.editor?.getText()).toContain("Cost is higher today.")
    expect(caret(result)).toHaveLength(0)
    expect(puts()).toHaveLength(0)
  })
})
