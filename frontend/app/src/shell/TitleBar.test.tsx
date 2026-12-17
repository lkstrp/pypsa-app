/** The title bar: project switcher, command bar slot, undo and redo, On stage; on a global page just its title. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { listPanes, refKey } from "@/workspace/layout/model"
import { refOf, useLayoutStore } from "@/workspace"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import { LIST_META, PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { TitleBar } from "./TitleBar"

const P = PROJECT.id
const home = { kind: "home", projectId: P } as const
const library = { kind: "library", projectId: P } as const

const panes = () => listPanes(useLayoutStore.getState().projects[P].history.present).length

function renderBar(route: string) {
  const stub = stubFetch()
  stub.route("/api/v1/projects/", { data: [PROJECT], meta: { ...LIST_META, count: 1, total: 1 } })
  routeProject(stub, PROJECT)
  return renderApp(<TitleBar />, { route, stub })
}

beforeEach(() => {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject(P)
})

describe("TitleBar on a project page", () => {
  it("shows the project name as the switcher and On stage", async () => {
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "Switch project" })).toHaveTextContent(
      PROJECT.name,
    )
    expect(screen.getByRole("button", { name: "On stage" })).toBeInTheDocument()
  })

  it("names the URL's project before the workspace makes it active", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    renderBar(`/projects/${P}`)
    const trigger = await screen.findByRole("button", { name: "Switch project" })
    expect(trigger).toHaveTextContent(PROJECT.name)
    await userEvent.click(trigger)
    expect(await screen.findByRole("button", { name: /project settings/i })).toBeInTheDocument()
  })

  it("disables undo and redo on a fresh history", async () => {
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "Undo" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Redo" })).toBeDisabled()
  })

  it("undoes a split and redoes it", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(library)
    const root = useLayoutStore.getState().projects[P].history.present.root
    if (root?.type !== "pane") throw new Error("expected one pane")
    store.split(refOf(library), root.id, "right")
    renderBar(`/projects/${P}`)
    expect(panes()).toBe(2)

    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(panes()).toBe(1)
    expect(screen.getByRole("button", { name: "Redo" })).toBeEnabled()

    await userEvent.click(screen.getByRole("button", { name: "Redo" }))
    expect(panes()).toBe(2)
  })

  it("asks before Undo closes a surface with unsaved edits", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(library)
    store.markDirty(P, refOf(library))
    renderBar(`/projects/${P}`)

    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
    const keys = listPanes(useLayoutStore.getState().projects[P].history.present).flatMap((p) =>
      p.tabs.map((t) => refKey(t.ref)),
    )
    expect(keys).toContain(refKey(refOf(library)))
    useDialogStore.setState({ open: null })
  })
})

describe("TitleBar on a global page", () => {
  it("names the page and hides the project controls", () => {
    renderBar("/projects")
    expect(screen.getByRole("heading", { name: "All projects" })).toBeInTheDocument()
    for (const name of ["Switch project", "Undo", "Redo", "On stage"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument()
    }
  })
})
