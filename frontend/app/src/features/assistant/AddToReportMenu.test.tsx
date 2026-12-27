/**
 * The "Add to report" menu: its target order, the append it posts, the toasts and the viewer gate.
 */
import type { QueryClient } from "@tanstack/react-query"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ProjectContentsResponse, ReportDocument } from "@/lib/api/types"
import { reportDoc } from "@/test/fixtures/documents"
import { useLayoutStore } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
  testQueryClient,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import { AddToReportMenu } from "./AddToReportMenu"

afterEach(() => {
  useLayoutStore.setState({ projects: {}, activeProjectId: null })
})

const BLOCK = "| Carrier | GW |\n| --- | --- |\n| Solar | 3 |"
const ADDRESS = "chart:00000000-0000-4000-8000-0000000000c1"
const ID = (n: number) => `00000000-0000-4000-8000-00000000000${n}`

const ref = (n: number, name: string, updated: string) => ({
  id: ID(n),
  name,
  slug: name.toLowerCase(),
  network_paths: [],
  created_at: "2026-08-01T10:00:00Z",
  updated_at: updated,
})

const CONTENTS: ProjectContentsResponse = {
  ...EMPTY_CONTENTS,
  reports: [
    ref(1, "Alpha", "2026-08-01T10:00:00Z"),
    ref(2, "Bravo", "2026-08-03T10:00:00Z"),
    ref(3, "Charlie", "2026-08-02T10:00:00Z"),
    ref(4, "Delta", "2026-08-04T10:00:00Z"),
  ],
}

const reportResponse = (n: number, name: string, markdown = "", version = 1): ReportDocument =>
  reportDoc({
    id: ID(n),
    name,
    slug: name.toLowerCase(),
    markdown,
    version,
    project_id: PROJECT.id,
  })

function openTabs(focusedId: string | null, otherIds: string[]) {
  const desc = (id: string) => ({ kind: "report" as const, reportId: id, projectId: PROJECT.id })
  seedTabs([])
  useLayoutStore.getState().setActiveProject(PROJECT.id)
  const store = useLayoutStore.getState()
  if (focusedId) store.open(desc(focusedId))
  for (const id of otherIds) store.open(desc(id), { background: true })
}

function mount(
  opts: {
    role?: "editor" | "viewer"
    contents?: ProjectContentsResponse
    addition?: { address: string } | { block: string }
    client?: QueryClient
  } = {},
) {
  const http = stubFetch()
  routeProject(
    http,
    { ...PROJECT, effective_role: opts.role ?? "editor" },
    {
      contents: opts.contents ?? CONTENTS,
    },
  )
  const addition = opts.addition ?? { block: BLOCK }
  renderApp(<AddToReportMenu projectId={PROJECT.id} {...addition} />, {
    stub: http,
    client: opts.client,
  })
  return http
}

const DOCS = `/api/v1/projects/${PROJECT.id}/documents`
const appends = (http: FetchStub) => http.requests.filter((r) => r.method === "PUT")

/** A report that reads empty and answers a save with the saved body. */
function routeReport(http: FetchStub, n: number, name: string, markdown = "") {
  http.route(`${DOCS}/${ID(n)}`, (req: { method: string; body: unknown }) =>
    req.method === "PUT"
      ? reportResponse(n, name, (req.body as { body: { markdown: string } }).body.markdown, 2)
      : reportResponse(n, name, markdown),
  )
}

async function openMenu() {
  const user = userEvent.setup()
  await user.click(await screen.findByRole("button", { name: "Add to report" }))
  return user
}

describe("AddToReportMenu", () => {
  it("lists the focused report first, then open tabs, then the rest by updated_at", async () => {
    // Focus Charlie, Alpha is open in a second tab, Bravo and Delta are not open.
    openTabs(ID(3), [ID(1)])
    mount()
    await openMenu()

    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual([
      "Charlie",
      "Alpha",
      "Delta",
      "Bravo",
      "Create report…",
    ])
  })

  it("shows Create report… alone for a project with no reports", async () => {
    mount({ contents: EMPTY_CONTENTS })
    await openMenu()

    const items = await screen.findAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Create report…"])
  })

  it("cites a table by a ::table line", async () => {
    const http = mount({ addition: { address: "table:t1" } })
    routeReport(http, 2, "Bravo")
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(appends(http)[0].body).toMatchObject({
      body: { markdown: '::table{address="table:t1"}' },
    })
  })

  it("posts the block to the chosen report and toasts with Open", async () => {
    const http = mount()
    routeReport(http, 2, "Bravo")
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(appends(http)[0]).toMatchObject({
      method: "PUT",
      path: `${DOCS}/${ID(2)}`,
      body: { kind: "report", version: 1, body: { markdown: BLOCK } },
    })
    expect(toasts()).toEqual([{ kind: "success", message: "Added to Bravo", action: "Open" }])
  })

  it("adds a chart as the citation of its address, without a definition", async () => {
    const http = mount({ addition: { address: ADDRESS } })
    routeReport(http, 2, "Bravo")
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(appends(http)[0]).toMatchObject({
      body: { body: { markdown: `::chart{address="${ADDRESS}"}` } },
    })
  })

  it("says Already in when nothing was appended", async () => {
    const http = mount()
    routeReport(http, 2, "Bravo", BLOCK)
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Bravo" }))

    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()).toEqual([{ kind: "success", message: "Already in Bravo", action: "Open" }])
  })

  it("creates a report for Create report… and appends the block to it", async () => {
    const http = mount({ contents: EMPTY_CONTENTS })
    http.route(DOCS, reportResponse(5, "New report"), 201)
    routeReport(http, 5, "New report")
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Create report…" }))

    await waitFor(() => expect(appends(http)).toHaveLength(1))
    expect(http.requests.find((r) => r.method === "POST" && r.path === DOCS)?.body).toMatchObject({
      kind: "report",
      name: "New report",
    })
    await waitFor(() =>
      expect(toasts().at(-1)).toEqual({
        kind: "success",
        message: "Added to New report",
        action: "Open",
      }),
    )
  })

  it("disables the trigger while Create report… is still being created", async () => {
    const http = mount({ contents: EMPTY_CONTENTS })
    http.route(DOCS, reportResponse(5, "New report"), 201)
    routeReport(http, 5, "New report")
    const inner = globalThis.fetch
    let release = () => {}
    const gate = new Promise<void>((resolve) => (release = resolve))
    vi.stubGlobal("fetch", (input: Request | string, init?: RequestInit) => {
      const req = typeof input === "string" ? new Request(input, init) : input
      return req.method === "POST" && req.url.endsWith("/documents")
        ? gate.then(() => inner(input, init))
        : inner(input, init)
    })
    const user = await openMenu()
    await user.click(await screen.findByRole("menuitem", { name: "Create report…" }))

    expect(screen.getByRole("button", { name: "Add to report" })).toBeDisabled()
    release()
    await waitFor(() => expect(appends(http)).toHaveLength(1))
  })

  it("renders nothing for a viewer", async () => {
    const client = testQueryClient()
    const http = mount({ role: "viewer", client })
    // The role arrives with the project, so the look has to wait for its answer.
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === `/api/v1/projects/${PROJECT.id}`)).toBe(true),
    )
    await waitFor(() => expect(client.isFetching()).toBe(0))
    expect(screen.queryByRole("button")).toBeNull()
  })
})
