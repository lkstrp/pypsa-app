/**
 * The document routes: lists, saves with the version token, restore, delete, create,
 * duplicate and the append a chat makes to a report.
 */
import { waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import {
  apiRequests,
  renderAppHook,
  stubFetch,
  testQueryClient,
  toasts,
} from "@/test/query-harness"
import { mapDoc, reportDoc, tableDoc, versionInfo } from "@/test/fixtures/documents"
import { boardKeys } from "./boards"
import { projectKeys } from "./projects"
import {
  DocumentConflictError,
  appendToReport,
  createDocument,
  documentKeys,
  duplicateDocument,
  newerToken,
  putDocument,
  useDeleteDocument,
  useDocument,
  useDocumentAt,
  useDocumentVersions,
  useDocuments,
  useRestoreDocument,
  useSaveDocument,
} from "./documents"

const DOCS = "/api/v1/projects/p1/documents"

/** Run a write while a read of the document hangs, answer the read late and return the cache. */
async function writeDuringRead(
  written: ReturnType<typeof reportDoc>,
  write: (hooks: {
    save: ReturnType<typeof useSaveDocument>
    restore: ReturnType<typeof useRestoreDocument>
  }) => Promise<unknown>,
) {
  const http = stubFetch()
  let answerRead = (_doc: unknown) => {}
  http.route(`${DOCS}/r1`, (req: { method: string }) =>
    req.method === "PUT"
      ? written
      : new Promise((resolve) => {
          answerRead = resolve
        }),
  )
  http.route(`${DOCS}/r1/versions/1/restore`, written)
  const old = reportDoc({ name: "Old", version: 2 })
  const qc = testQueryClient()
  qc.setQueryDefaults(documentKeys.detail("r1"), { gcTime: Infinity })
  qc.setQueryData(documentKeys.detail("r1"), old)
  const { result } = renderAppHook(
    () => ({
      doc: useDocument("p1", "r1"),
      save: useSaveDocument(),
      restore: useRestoreDocument(),
    }),
    { stub: http, client: qc },
  )
  const read = result.current.doc.refetch()
  await waitFor(() => expect(http.requests.some((r) => r.method === "GET")).toBe(true))
  await write(result.current)
  answerRead(old)
  await read
  return qc.getQueryData(documentKeys.detail("r1"))
}

describe("useDocuments", () => {
  it("lists one kind of a project and caches under documentKeys.list", async () => {
    const http = stubFetch()
    http.route(DOCS, [])
    const { result, client } = renderAppHook(() => useDocuments("p1", "map"), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    const request = apiRequests(http)[0]
    expect(new URL(request.url).searchParams.get("kind")).toBe("map")
    expect(client.getQueryData(documentKeys.list("p1", "map"))).toEqual([])
  })

  it("does not fetch without a project", async () => {
    const http = stubFetch()
    const { result } = renderAppHook(() => useDocuments(undefined, "report"), { stub: http })
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(result.current.fetchStatus).toBe("idle")
    expect(apiRequests(http)).toHaveLength(0)
  })
})

describe("useDocument and useDocumentVersions", () => {
  it("read the document and its versions under the project", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/r1`, reportDoc({ version: 2 }))
    http.route(`${DOCS}/r1/versions`, [versionInfo(2), versionInfo(1)])
    const { result } = renderAppHook(
      () => ({ doc: useDocument("p1", "r1"), versions: useDocumentVersions("p1", "r1") }),
      { stub: http },
    )
    await waitFor(() => expect(result.current.versions.isSuccess).toBe(true))
    expect(result.current.doc.data?.version.number).toBe(2)
    expect(result.current.versions.data?.map((v) => v.number)).toEqual([2, 1])
  })
})

describe("useDocumentAt", () => {
  it.each([
    ["report:r1@2", "2"],
    ["report:r1", null],
  ])("reads %s at its pinned version, else the current one", async (address, version) => {
    const http = stubFetch()
    http.route(`${DOCS}/r1`, reportDoc({ version: 2 }))
    const { result } = renderAppHook(() => useDocumentAt("p1", address), { stub: http })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(new URL(apiRequests(http)[0].url).searchParams.get("version")).toBe(version)
  })
})

describe("newerToken", () => {
  it("compares numbers and gives the second on a tie", () => {
    expect(newerToken(10, 9)).toBe(10)
    expect(newerToken(9, 10)).toBe(10)
    expect(newerToken(undefined, 3)).toBe(3)
  })
})

describe("useSaveDocument", () => {
  it("drops a read that started before a rename at the same version", async () => {
    const cached = await writeDuringRead(reportDoc({ name: "New", version: 2 }), ({ save }) =>
      save.mutateAsync({
        projectId: "p1",
        id: "r1",
        body: { kind: "report", version: 2, name: "New", autosave: false },
      }),
    )
    expect(cached).toMatchObject({ name: "New" })
  })

  it("sends the base version, caches the answer and refreshes the sidebar", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/r1`, reportDoc({ name: "Renamed", version: 3 }))
    const { result, client } = renderAppHook(() => useSaveDocument(), { stub: http })
    const invalidate = vi.spyOn(client, "invalidateQueries")
    client.setQueryDefaults(documentKeys.detail("r1"), { gcTime: Infinity })
    result.current.mutate({
      projectId: "p1",
      id: "r1",
      body: { kind: "report", version: 2, name: "Renamed", autosave: false },
    })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests.find((r) => r.method === "PUT")?.body).toEqual({
      kind: "report",
      version: 2,
      name: "Renamed",
      autosave: false,
    })
    expect(client.getQueryData(documentKeys.detail("r1"))).toMatchObject({
      version: { number: 3 },
    })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: projectKeys.contents("p1") })
  })

  it("throws the conflict with the server's document", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/r1`, { detail: "changed", document: reportDoc({ version: 5 }) }, 409)
    const client = testQueryClient()
    client.setQueryDefaults(documentKeys.versions("r1"), { gcTime: Infinity })
    client.setQueryData(documentKeys.versions("r1"), [versionInfo(2)])
    const { result } = renderAppHook(() => useSaveDocument(), { stub: http, client })
    const error = await result.current
      .mutateAsync({
        projectId: "p1",
        id: "r1",
        body: { kind: "report", version: 2, autosave: true },
      })
      .catch((e) => e)
    expect(error).toBeInstanceOf(DocumentConflictError)
    expect((error as DocumentConflictError).current?.version.number).toBe(5)
    expect(client.getQueryState(documentKeys.versions("r1"))?.isInvalidated).toBe(true)
  })
})

describe("putDocument", () => {
  it("drops a read that started before a rename at the same version", async () => {
    const http = stubFetch()
    let answerRead = (_doc: unknown) => {}
    http.route(`${DOCS}/m1`, (req: { method: string }) =>
      req.method === "PUT"
        ? mapDoc({ name: "New" })
        : new Promise((resolve) => {
            answerRead = resolve
          }),
    )
    const qc = testQueryClient()
    qc.setQueryDefaults(documentKeys.detail("m1"), { gcTime: Infinity })
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ name: "Old" }))
    const { result } = renderAppHook(() => useDocument("p1", "m1"), { stub: http, client: qc })
    const read = result.current.refetch()
    await waitFor(() => expect(http.requests.some((r) => r.method === "GET")).toBe(true))

    await putDocument(qc, "p1", "m1", { kind: "map", version: 1, name: "New", autosave: true })
    answerRead(mapDoc({ name: "Old" }))
    await read

    expect(qc.getQueryData<{ name: string }>(documentKeys.detail("m1"))?.name).toBe("New")
  })

  it("marks a pinned read stale, which carries the document's name", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/m1`, mapDoc({ name: "New" }))
    const qc = testQueryClient()
    qc.setQueryDefaults(documentKeys.pinned("m1", 1), { gcTime: Infinity })
    qc.setQueryData(documentKeys.pinned("m1", 1), mapDoc({ name: "Old" }))

    await putDocument(qc, "p1", "m1", { kind: "map", version: 1, name: "New", autosave: true })

    expect(qc.getQueryState(documentKeys.pinned("m1", 1))?.isInvalidated).toBe(true)
  })

  it("keeps a newer cached copy when a late 409 carries an older one", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/m1`, { detail: "changed", document: mapDoc({ version: 2 }) }, 409)
    const qc = testQueryClient()
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ version: 4 }))
    const err = await putDocument(qc, "p1", "m1", {
      kind: "map",
      version: 1,
      autosave: true,
    }).catch((e) => e)
    expect(err).toBeInstanceOf(DocumentConflictError)
    expect(
      qc.getQueryData<{ version: { number: number } }>(documentKeys.detail("m1"))?.version.number,
    ).toBe(4)
  })

  it("caches a newer 409 copy over an older cached one", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/m1`, { detail: "changed", document: mapDoc({ version: 4 }) }, 409)
    const qc = testQueryClient()
    qc.setQueryData(documentKeys.detail("m1"), mapDoc({ version: 1 }))
    await putDocument(qc, "p1", "m1", { kind: "map", version: 1, autosave: true }).catch(() => {})
    expect(
      qc.getQueryData<{ version: { number: number } }>(documentKeys.detail("m1"))?.version.number,
    ).toBe(4)
  })

  it("does not cache the 409 copy for a draft that is gone", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/m1`, { detail: "changed", document: mapDoc({ version: 4 }) }, 409)
    const qc = testQueryClient()
    await putDocument(
      qc,
      "p1",
      "m1",
      { kind: "map", version: 1, autosave: true },
      () => false,
    ).catch(() => {})
    expect(qc.getQueryData(documentKeys.detail("m1"))).toBeUndefined()
  })
})

describe("useRestoreDocument", () => {
  it("drops a read that started before the restore", async () => {
    const cached = await writeDuringRead(reportDoc({ version: 3 }), ({ restore }) =>
      restore.mutateAsync({ projectId: "p1", id: "r1", number: 1 }),
    )
    expect(cached).toMatchObject({ version: { number: 3 } })
  })

  it("posts the restore and caches the new version", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/r1/versions/2/restore`, reportDoc({ version: 4 }))
    const { result, client } = renderAppHook(() => useRestoreDocument(), { stub: http })
    client.setQueryDefaults(documentKeys.detail("r1"), { gcTime: Infinity })
    result.current.mutate({ projectId: "p1", id: "r1", number: 2 })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(http.requests.some((r) => r.method === "POST")).toBe(true)
    expect(client.getQueryData(documentKeys.detail("r1"))).toMatchObject({ version: { number: 4 } })
    expect(toasts()).toContainEqual(expect.objectContaining({ message: "Restored version 2" }))
  })
})

describe("useDeleteDocument", () => {
  it("resets the detail query so an active read refetches", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/rep1`, null, 204)
    const { result, client } = renderAppHook(() => useDeleteDocument(), { stub: http })
    const reset = vi.spyOn(client, "resetQueries")
    result.current.mutate({ projectId: "p1", id: "rep1", kind: "report" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(reset).toHaveBeenCalledWith({ queryKey: documentKeys.detail("rep1") })
  })

  it("refreshes the boards that drew a deleted chart", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/c1`, null, 204)
    const { result, client } = renderAppHook(() => useDeleteDocument(), { stub: http })
    const invalidate = vi.spyOn(client, "invalidateQueries")
    result.current.mutate({ projectId: "p1", id: "c1", kind: "chart" })
    await waitFor(() => expect(result.current.isSuccess).toBe(true))
    expect(invalidate).toHaveBeenCalledWith({ queryKey: boardKeys.all("p1") })
  })
})

describe("createDocument", () => {
  it("seeds the detail and refreshes the lists and the project's contents", async () => {
    const http = stubFetch()
    http.route(DOCS, reportDoc({ id: "r9", name: "New report" }), 201)
    const client = testQueryClient()
    const invalidate = vi.spyOn(client, "invalidateQueries")
    const doc = await createDocument(client, "p1", { kind: "report", name: "New report" })
    expect(doc.id).toBe("r9")
    expect(http.requests[0].body).toEqual({ kind: "report", name: "New report" })
    expect(client.getQueryData(documentKeys.detail("r9"))).toMatchObject({ id: "r9" })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: documentKeys.lists() })
    expect(invalidate).toHaveBeenCalledWith({ queryKey: projectKeys.contents("p1") })
  })
})

describe("duplicateDocument", () => {
  it("posts the duplicate and caches the copy", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/m1/duplicate`, mapDoc({ id: "m2", name: "Map copy" }), 201)
    const client = testQueryClient()
    const copy = await duplicateDocument(client, "p1", "m1")
    expect(copy.id).toBe("m2")
    expect(client.getQueryData(documentKeys.detail("m2"))).toMatchObject({ name: "Map copy" })
  })
})

describe("appendToReport", () => {
  const BLOCK = '::chart{source="statistics" form="bar"}'

  it("saves the block after the body against the version it read", async () => {
    const http = stubFetch()
    http.reply(reportDoc({ markdown: "Intro\n", version: 3 }))
    http.reply(reportDoc({ markdown: `Intro\n\n${BLOCK}`, version: 4 }))
    const client = testQueryClient()
    const out = await appendToReport(client, "p1", "r1", BLOCK)
    expect(out.appended).toBe(true)
    expect(http.requests[1].body).toEqual({
      kind: "report",
      version: 3,
      body: { markdown: `Intro\n\n${BLOCK}` },
      autosave: false,
    })
    expect(client.getQueryData(documentKeys.detail("r1"))).toMatchObject({ version: { number: 4 } })
  })

  it("skips a block the report already has, without a save", async () => {
    const http = stubFetch()
    http.reply(reportDoc({ markdown: `Intro\n\n  ${BLOCK}  \n\nOutro`, version: 3 }))
    const out = await appendToReport(testQueryClient(), "p1", "r1", BLOCK)
    expect(out.appended).toBe(false)
    expect(http.requests.map((r) => r.method)).toEqual(["GET"])
  })

  it("reads again and retries after a conflict", async () => {
    const http = stubFetch()
    http.reply(reportDoc({ markdown: "A", version: 1 }))
    http.reply({ detail: "changed", document: reportDoc({ markdown: "A\n\nB", version: 2 }) }, 409)
    http.reply(reportDoc({ markdown: "A\n\nB", version: 2 }))
    http.reply(reportDoc({ markdown: `A\n\nB\n\n${BLOCK}`, version: 3 }))
    const out = await appendToReport(testQueryClient(), "p1", "r1", BLOCK)
    expect(out.appended).toBe(true)
    const saves = http.requests.filter((r) => r.method === "PUT")
    expect(saves.map((r) => (r.body as { version: number }).version)).toEqual([1, 2])
  })

  it("gives up after three conflicts", async () => {
    const http = stubFetch()
    for (let n = 1; n <= 3; n++) {
      http.reply(reportDoc({ markdown: "A", version: n }))
      http.reply({ detail: "changed", document: reportDoc({ version: n + 1 }) }, 409)
    }
    await expect(appendToReport(testQueryClient(), "p1", "r1", BLOCK)).rejects.toBeInstanceOf(
      DocumentConflictError,
    )
    expect(http.requests.filter((r) => r.method === "PUT")).toHaveLength(3)
  })
})

describe("a saved report that cites a table", () => {
  it("rereads the unlisted tables it cites, which the save lists", async () => {
    const http = stubFetch()
    http.route(`${DOCS}/r1`, reportDoc({ markdown: '::table{address="table:t1"}' }))
    const client = testQueryClient()
    client.setQueryData(documentKeys.detail("t1"), { ...tableDoc(), listed: false })
    client.setQueryData(documentKeys.detail("t2"), { ...tableDoc(), id: "t2", listed: false })
    const { result } = renderAppHook(() => useSaveDocument(), { stub: http, client })

    await result.current.mutateAsync({
      projectId: "p1",
      id: "r1",
      body: { kind: "report", version: 1, body: { markdown: "" }, autosave: false },
    })

    const stale = (id: string) => client.getQueryState(documentKeys.detail(id))?.isInvalidated
    expect([stale("t1"), stale("t2")]).toEqual([true, false])
  })
})

describe("appendToReport of a chart's address", () => {
  const ADDRESS = "network:networks/base.nc#results/capacity"
  const LINE = `::chart{address="${ADDRESS}"}`

  /** A report holding `markdown`, which a save replaces, and the writes it got. */
  function report(markdown: string) {
    const http = stubFetch()
    let stored = markdown
    http.route(`${DOCS}/r1`, (req: { method: string; body: unknown }) => {
      // Saving gives each chart line its id.
      if (req.method === "PUT")
        stored = (req.body as { body: { markdown: string } }).body.markdown.replace(
          /"\}$/,
          '" id="c1"}',
        )
      return reportDoc({ markdown: stored })
    })
    const qc = testQueryClient()
    return {
      add: () => appendToReport(qc, "p1", "r1", LINE, ADDRESS),
      writes: () => http.requests.filter((r) => r.method === "PUT"),
      stored: () => stored,
    }
  }

  it("leaves one citation when the same chart is added twice", async () => {
    const { add, writes, stored } = report("# Costs")

    expect((await add()).appended).toBe(true)
    expect((await add()).appended).toBe(false)

    expect(writes()).toHaveLength(1)
    expect(stored()).toBe(`# Costs\n\n::chart{address="${ADDRESS}" id="c1"}`)
  })

  it("leaves a report that cites the address under a frame of its own", async () => {
    const { add, writes } = report(`::chart{address="${ADDRESS}" id="c4" caption="Ours"}`)

    expect((await add()).appended).toBe(false)
    expect(writes()).toEqual([])
  })

  it.each([
    ["another version of it", `::chart{address="${ADDRESS}@1" id="c1"}`],
    ["a code block showing the line", `\`\`\`md\n${LINE}\n\`\`\``],
  ])("adds the chart to a report holding only %s", async (_, markdown) => {
    const { add, stored } = report(markdown)

    expect((await add()).appended).toBe(true)
    expect(stored().startsWith(`${markdown}\n\n`)).toBe(true)
  })
})
