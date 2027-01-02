import { act, screen, waitFor, within } from "@testing-library/react"
import { reportDoc } from "@/test/fixtures/documents"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { resetLayoutStore, stageKeys } from "@/workspace/layout/test-support"
import { useLayoutStore } from "@/workspace"
import {
  EMPTY_CONTENTS,
  LIST_META,
  RUN,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { HomeSurface } from "./HomeSurface"
import { openHome } from "./open-home"

const run = (id: string, status: (typeof RUN)["status"]) => ({
  ...RUN,
  id,
  project_id: "A",
  configfile: `config/${id}.yaml`,
  status,
})

let stub: FetchStub

beforeEach(() => {
  stub = stubFetch()
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("A")
  useDialogStore.setState({ open: null })
  stub.route("/api/v1/projects/A", {
    id: "A",
    name: "Alpha",
    effective_role: "owner",
    instance_visible: false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  })
  stub.route("/api/v1/runs/", {
    data: [run("bad1", "FAILED"), run("live1", "RUNNING")],
    meta: { ...LIST_META, total: 2, count: 2 },
  })
  stub.route("/api/v1/runs/live1/jobs", { jobs: [], rules: [], graph_truncated: false })
  stub.route("/api/v1/projects/A/contents", EMPTY_CONTENTS)
  stub.route("/api/v1/projects/A/documents", [])
  stub.route("/api/v1/projects/A/networks", { data: [] })
})

const report = (id: string) => ({
  id,
  name: `Report ${id}`,
  slug: `report-${id}`,
  network_paths: [],
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
})

const render = () =>
  renderApp(<HomeSurface projectId="A" />, {
    route: "/projects/A",
    stub,
    auth: { version: { runs_enabled: true } },
  })

describe("HomeSurface", () => {
  it("lists failed and running runs under Needs you, and opens one", async () => {
    render()
    expect(await screen.findByRole("heading", { name: "Needs you" })).toBeInTheDocument()
    await userEvent.click(await screen.findByRole("button", { name: /bad1/ }))
    expect(stageKeys()).toEqual(["run:bad1"])
  })

  it("words run states with the shared run-status labels", async () => {
    stub.route("/api/v1/runs/", {
      data: [run("bad1", "CRASHED"), { ...run("live1", "RUNNING"), cancelling: true }],
      meta: { ...LIST_META, total: 2, count: 2 },
    })
    render()
    expect(await screen.findByRole("button", { name: /bad1.*Error/ })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: /live1.*Cancelling/ })).toBeInTheDocument()
  })

  it("lists recents that are not on stage under Where you left off", async () => {
    stub.route("/api/v1/projects/A/contents", {
      ...EMPTY_CONTENTS,
      reports: [report("r1"), report("r2")],
    })
    for (const id of ["r1", "r2"])
      stub.route(`/api/v1/projects/A/documents/${id}`, () =>
        reportDoc({ id, name: `Report ${id}`, project_id: "A" }),
      )
    const store = useLayoutStore.getState()
    store.open({ kind: "report", reportId: "r1", projectId: "A" })
    store.open({ kind: "report", reportId: "r2", projectId: "A" })
    store.close({ kind: "report", id: "r2" })
    render()
    expect(await screen.findByRole("heading", { name: "Where you left off" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: /Report r2/ })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Report r1/ })).not.toBeInTheDocument()
  })

  it("drops a recent the project's library no longer lists", async () => {
    stub.route("/api/v1/projects/A/contents", { ...EMPTY_CONTENTS, reports: [report("r1")] })
    for (const id of ["r1", "r2"])
      stub.route(`/api/v1/projects/A/documents/${id}`, () =>
        reportDoc({ id, name: `Report ${id}`, project_id: "A" }),
      )
    const store = useLayoutStore.getState()
    store.open({ kind: "report", reportId: "r1", projectId: "A" })
    store.open({ kind: "report", reportId: "r2", projectId: "A" })
    store.close({ kind: "report", id: "r1" })
    store.close({ kind: "report", id: "r2" })
    render()
    expect(await screen.findByRole("button", { name: /Report r1/ })).toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: /Report r2|^report$/ })).not.toBeInTheDocument(),
    )
  })

  it("keeps the rest of Home when a library list fails", async () => {
    stub.route("/api/v1/projects/A/contents", { detail: "boom" }, 500)
    const { client } = render()
    // The failure has to have landed, before it the rest shows either way.
    await waitFor(() =>
      expect(client.getQueryState(["project", "A", "contents"])?.status).toBe("error"),
    )
    expect(await screen.findByRole("heading", { name: "Needs you" })).toBeInTheDocument()
  })

  it("ends with the starters and has no topic section", async () => {
    render()
    expect(await screen.findByRole("group", { name: "Starters" })).toBeInTheDocument()
    expect(await screen.findByRole("heading", { name: "Needs you" })).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Ask the assistant" })).not.toBeInTheDocument()
  })

  it("runs the starters", async () => {
    render()
    const starters = await screen.findByRole("group", { name: "Starters" })
    await userEvent.click(within(starters).getByRole("button", { name: "Import network" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "upload-network", projectId: "A" })
  })
})

describe("openHome", () => {
  it("does nothing on an empty stage", () => {
    openHome("A")
    expect(stageKeys()).toEqual([])
  })

  it("brings the editor back over the mobile chat on an empty stage", () => {
    const { frame } = useLayoutStore.getState()
    useLayoutStore.setState({ frame: { ...frame, mobileView: "chat" } })
    openHome("A")
    expect(useLayoutStore.getState().frame.mobileView).toBe("editor")
  })

  it("opens the home tab on an empty stage while chat-only", () => {
    useLayoutStore.getState().setChatOnly(true)
    act(() => openHome("A"))
    expect(stageKeys()).toEqual(["home:"])
  })

  it("opens the home tab when the stage holds a surface", () => {
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "A" })
    act(() => openHome("A"))
    expect(stageKeys()).toEqual(["report:r1", "home:"])
  })
})
