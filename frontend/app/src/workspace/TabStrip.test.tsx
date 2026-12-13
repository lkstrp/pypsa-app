/** The tab strip's inline rename: the title turns into the rename input for the renaming tab. */
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { useMapDocStore } from "@/features/map/doc"
import {
  PROJECT,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
} from "@/test/query-harness"
import { useRenameStore } from "./rename"
import { useTabStore } from "./store"
import { TabStrip } from "./TabStrip"
import type { TabEntry } from "./types"

const MAP: TabEntry = {
  key: "map:m1",
  desc: { kind: "map", projectId: "p1", mapId: "m1" },
  state: { fields: {}, scratch: {} },
}
const REPORT: TabEntry = {
  key: "report:r1",
  desc: { kind: "report", reportId: "r1", projectId: "p1" },
  state: { fields: {}, scratch: {} },
}

const map = { id: "m1", name: "Plan", project_id: "p1", spec: { version: 1, layers: [] } }
let http: FetchStub
const puts = () => http.requests.filter((r) => r.method === "PUT")

function setup(role: "editor" | "viewer" = "editor") {
  http = stubFetch()
  http.route("/api/v1/projects/p1", { ...PROJECT, id: "p1", effective_role: role })
  http.route("/api/v1/reports/r1", { detail: "none" }, 404)
  http.route("/api/v1/maps/m1", (req: { method: string }) =>
    req.method === "PUT"
      ? { ...map, name: "Renamed", created_at: "x", updated_at: "2026-08-04T10:00:05" }
      : { ...map, created_at: "x", updated_at: "2026-08-04T10:00:00" },
  )
  const group = { id: "g1", entries: [MAP, REPORT], activeKey: MAP.key }
  useTabStore.setState({
    activeProjectId: "p1",
    projects: { p1: { groups: [group], focusedGroupId: "g1" } },
  })
  renderApp(<TabStrip group={group} />, { stub: http, client: testQueryClient() })
}

const start = (entry: TabEntry, kindKey: string) =>
  act(() =>
    useRenameStore.getState().startRename({
      kind: entry.desc.kind,
      key: kindKey,
      where: "tab",
    }),
  )

beforeEach(() => {
  useTabStore.setState(useTabStore.getInitialState())
  useMapDocStore.setState(useMapDocStore.getInitialState())
  useRenameStore.setState(useRenameStore.getInitialState())
})

describe("TabStrip rename", () => {
  it("shows the input in the tab title and Enter renames", async () => {
    setup()
    await screen.findByText("Plan")
    start(MAP, "m1")
    const input = await screen.findByRole("textbox", { name: /rename/i })
    expect(input).toHaveValue("Plan")
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed{Enter}")
    expect(useRenameStore.getState().renaming).toBeNull()
    await waitFor(() => expect(puts()).toHaveLength(1), { timeout: 3000 })
    expect((puts()[0].body as { name: string }).name).toBe("Renamed")
  })

  it("Escape cancels and renames nothing", async () => {
    setup()
    await screen.findByText("Plan")
    start(MAP, "m1")
    await userEvent.type(await screen.findByRole("textbox", { name: /rename/i }), "x{Escape}")
    expect(screen.queryByRole("textbox")).toBeNull()
    expect(useRenameStore.getState().renaming).toBeNull()
    expect(puts()).toHaveLength(0)
  })

  it("an unchanged or empty value commits nothing", async () => {
    setup()
    await screen.findByText("Plan")
    start(MAP, "m1")
    await userEvent.type(await screen.findByRole("textbox", { name: /rename/i }), "{Enter}")
    start(MAP, "m1")
    const input = await screen.findByRole("textbox", { name: /rename/i })
    await userEvent.clear(input)
    await userEvent.type(input, "{Enter}")
    await new Promise((r) => setTimeout(r, 800))
    expect(puts()).toHaveLength(0)
  })

  it("shows no input to a viewer", async () => {
    setup("viewer")
    await screen.findByText("Plan")
    await new Promise((r) => setTimeout(r, 50))
    start(MAP, "m1")
    expect(screen.queryByRole("textbox")).toBeNull()
  })

  it("never shows an input for a kind without useRename", async () => {
    setup()
    await screen.findByText("Plan")
    start(REPORT, "r1")
    expect(screen.queryByRole("textbox")).toBeNull()
  })
})
