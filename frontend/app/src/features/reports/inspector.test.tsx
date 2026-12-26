/** The report's inspector sections beside the real report content in one tab provider. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { Editor } from "@tiptap/core"
import { beforeAll, beforeEach, describe, expect, it } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { ReportDocument } from "@/lib/api/types"
import { reportDoc, versionInfo } from "@/test/fixtures/documents"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { TabProvider, useLayoutStore, useOpenDescriptors } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import { Inspector } from "@/workspace/stage/Inspector"
import { REPORT_KIND } from "./kind"
import ReportTab from "./ReportTab"

Range.prototype.getClientRects = () =>
  ({
    length: 0,
    item: () => null,
    [Symbol.iterator]: [][Symbol.iterator],
  }) as never
Range.prototype.getBoundingClientRect = () => new DOMRect()

let http: FetchStub

const report = (
  partial: Partial<Omit<ReportDocument, "body" | "version">> & { markdown?: string } = {},
): ReportDocument =>
  reportDoc({
    name: "Overview",
    slug: "overview",
    markdown: "## Section One\n\nBody.\n\n### Sub\n\nMore.",
    created_at: "2026-08-04T10:00:00",
    updated_at: "2026-08-05T10:00:00",
    ...partial,
  })

const project = {
  id: "p1",
  name: "Alpha",
  effective_role: "owner" as const,
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-08-01T00:00:00Z",
  updated_at: "2026-08-01T00:00:00Z",
}

const contents = (networkPaths: string[]) => ({
  networks: [],
  reports: [
    {
      id: "r1",
      name: "Overview",
      slug: "overview",
      created_at: "2026-08-04T10:00:00",
      updated_at: "2026-08-05T10:00:00",
      network_paths: networkPaths,
    },
  ],
  sessions: [],
  other_session_count: 0,
})

function Harness() {
  const desc = useOpenDescriptors()[0]
  if (!desc) return null
  return (
    <TabProvider groupId="g1" desc={desc}>
      <QueryBoundary>
        <ReportTab />
      </QueryBoundary>
      <Inspector desc={desc} sections={REPORT_KIND.inspector} floating={false} />
    </TabProvider>
  )
}

const setup = (networkPaths: string[] = []) => {
  http.route("/api/v1/projects/p1/documents/r1", report())
  http.route("/api/v1/projects/p1/contents", contents(networkPaths), 200)
  seedTabs([{ kind: "report", reportId: "r1", projectId: "p1" }])
  renderApp(<Harness />, { stub: http })
}

const liveEditor = () => (globalThis as Record<string, unknown>).__reportEditor as Editor
const inspector = () => screen.getByTestId("inspector")

beforeAll(() => import("./sections"), 30_000)

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/projects/p1", project)
  http.route("/api/v1/runs/", {
    data: [],
    meta: { total: 0, count: 0, offset: 0, limit: 500 },
  })
  http.route("/api/v1/projects/p1/networks", { data: [] })
  http.route("/api/v1/projects/p1/documents", [])
  http.route("/api/v1/projects/p1/documents/r1/versions", [versionInfo(1)])
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
})

describe("the report inspector", () => {
  it("declares outline, properties, linked and history in that order", () => {
    expect(REPORT_KIND.inspector.map((s) => s.id)).toEqual([
      "outline",
      "properties",
      "linked",
      "history",
    ])
  })

  it("lists H2/H3 headings and updates after a doc replace that fires no update", async () => {
    setup()
    expect(await within(inspector()).findByRole("button", { name: "Section One" })).toBeTruthy()
    expect(within(inspector()).getByRole("button", { name: "Sub" })).toBeTruthy()

    liveEditor().commands.setContent("## Theirs", {
      contentType: "markdown",
      emitUpdate: false,
    })

    expect(await within(inspector()).findByRole("button", { name: "Theirs" })).toBeTruthy()
    expect(within(inspector()).queryByRole("button", { name: "Section One" })).toBeNull()
  })

  it("moves the selection to a heading on click", async () => {
    setup()
    await userEvent.click(await within(inspector()).findByRole("button", { name: "Sub" }))
    const { $from } = liveEditor().state.selection
    expect($from.parent.type.name).toBe("heading")
    expect($from.parent.textContent).toBe("Sub")
  })

  it("shows the muted line when there are no headings", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report({ markdown: "Just text." }))
    http.route("/api/v1/projects/p1/contents", contents([]), 200)
    seedTabs([{ kind: "report", reportId: "r1", projectId: "p1" }])
    renderApp(<Harness />, { stub: http })
    expect(await within(inspector()).findByText("No headings")).toBeTruthy()
  })

  it("shows the project name and the created and updated dates in properties", async () => {
    setup()
    expect(await within(inspector()).findByText("Alpha")).toBeTruthy()
    const times = inspector().querySelectorAll("[data-slot=property-list] time")
    expect([...times].map((t) => t.getAttribute("datetime"))).toEqual([
      "2026-08-04T10:00:00",
      "2026-08-05T10:00:00",
    ])
    expect(within(inspector()).getByText("Owner")).toBeTruthy()
  })

  it("lists linked networks and opens one on click", async () => {
    setup(["nets/base.nc", "nets/alt.nc"])
    await userEvent.click(await within(inspector()).findByRole("button", { name: "base.nc" }))
    expect(within(inspector()).getByRole("button", { name: "alt.nc" })).toBeTruthy()
    await waitFor(() => expect(useLayoutStore.getState().projects.p1).toBeDefined())
    expect(JSON.stringify(useLayoutStore.getState())).toContain("nets/base.nc")
  })

  it("shows the muted line when nothing is linked", async () => {
    setup([])
    expect(await within(inspector()).findByText("Nothing linked")).toBeTruthy()
  })

  it("claims nothing in linked while the project contents are loading", async () => {
    http.route("/api/v1/projects/p1/documents/r1", report())
    http.route("/api/v1/projects/p1/contents", () => new Promise(() => {}), 200)
    seedTabs([{ kind: "report", reportId: "r1", projectId: "p1" }])
    renderApp(<Harness />, { stub: http })
    expect(await within(inspector()).findByText("Alpha")).toBeTruthy()
    expect(within(inspector()).queryByText("Nothing linked")).toBeNull()
  })

  it("renders no floating TOC in the report content", async () => {
    setup()
    await within(inspector()).findByRole("button", { name: "Sub" })
    expect(document.querySelector(".report-toc")).toBeNull()
    expect(screen.queryAllByRole("navigation", { name: "Table of contents" })).toHaveLength(0)
  })

  it("restores an old version into the open editor without a conflict", async () => {
    http.route(
      "/api/v1/projects/p1/documents/r1",
      reportDoc({ name: "Overview", markdown: "New text.", version: 2 }),
    )
    http.route("/api/v1/projects/p1/contents", contents([]), 200)
    http.route("/api/v1/projects/p1/documents/r1/versions", [versionInfo(2), versionInfo(1)])
    http.route(
      "/api/v1/projects/p1/documents/r1/versions/1/restore",
      reportDoc({ name: "Overview", markdown: "Old text.", version: 3 }),
    )
    seedTabs([{ kind: "report", reportId: "r1", projectId: "p1" }])
    renderApp(<Harness />, { stub: http })
    await userEvent.click(await within(inspector()).findByRole("button", { name: "Restore" }))
    await waitFor(() => expect(liveEditor().getText()).toContain("Old text."))
    expect(http.requests.some((r) => r.method === "PUT")).toBe(false)
  })
})
