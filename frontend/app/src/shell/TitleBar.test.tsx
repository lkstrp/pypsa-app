/** The title bar: project switcher, command bar slot, undo and redo once the stage has history, On stage; on a global page just its title. */
import type { ReactNode } from "react"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { listTabs, refKey } from "@/workspace/layout/model"
import { refOf, useLayoutStore } from "@/workspace"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import { LIST_META, PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { CommandPalette } from "./CommandPalette"
import { TitleBar } from "./TitleBar"

let mobile = false
vi.mock("@/lib/hooks/use-mobile", () => ({ useIsMobile: () => mobile }))

const P = PROJECT.id
const home = { kind: "home", projectId: P } as const
const library = { kind: "library", projectId: P } as const

const groups = () => useLayoutStore.getState().projects[P].history.present.groups.length

function renderBar(route: string, commandBar?: ReactNode) {
  const stub = stubFetch()
  stub.route("/api/v1/projects/", { data: [PROJECT], meta: { ...LIST_META, count: 1, total: 1 } })
  routeProject(stub, PROJECT)
  return renderApp(<TitleBar commandBar={commandBar} />, { route, stub })
}

beforeEach(() => {
  mobile = false
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject(P)
})

describe("TitleBar on a project page", () => {
  it("shows the project name as the switcher and no On stage on desktop", async () => {
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "Switch project" })).toHaveTextContent(
      PROJECT.name,
    )
    expect(screen.queryByRole("button", { name: "On stage" })).not.toBeInTheDocument()
  })

  it("shows On stage below md only", async () => {
    mobile = true
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "On stage" })).toBeInTheDocument()
  })

  it("names the URL's project before the workspace makes it active", async () => {
    useLayoutStore.setState({ activeProjectId: null })
    renderBar(`/projects/${P}`)
    const trigger = await screen.findByRole("button", { name: "Switch project" })
    expect(trigger).toHaveTextContent(PROJECT.name)
    await userEvent.click(trigger)
    expect(await screen.findByRole("button", { name: /project settings/i })).toBeInTheDocument()
  })

  it("hides undo and redo on a fresh history", async () => {
    renderBar(`/projects/${P}`)
    await screen.findByRole("button", { name: "Switch project" })
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Redo" })).not.toBeInTheDocument()
  })

  it("hides undo and redo on a fresh history on a phone", async () => {
    mobile = true
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "On stage" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Account" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Redo" })).not.toBeInTheDocument()
  })

  it("shows both after one layout change", async () => {
    renderBar(`/projects/${P}`)
    await screen.findByRole("button", { name: "Switch project" })
    act(() => useLayoutStore.getState().open(home))
    expect(await screen.findByRole("button", { name: "Undo" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Redo" })).toBeDisabled()
  })

  it("keeps both after a full undo, undo dimmed", async () => {
    useLayoutStore.getState().open(home)
    renderBar(`/projects/${P}`)
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(screen.getByRole("button", { name: "Undo" })).toBeDisabled()
    expect(screen.getByRole("button", { name: "Redo" })).toBeEnabled()
  })

  it("leaves both enabled after a partial undo", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(library)
    renderBar(`/projects/${P}`)
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Redo" })).toBeEnabled()
  })

  it("undoes a new group and redoes it", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(library)
    store.newGroup(refOf(library), "right", null)
    renderBar(`/projects/${P}`)
    expect(groups()).toBe(2)

    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(groups()).toBe(1)
    expect(screen.getByRole("button", { name: "Redo" })).toBeEnabled()

    await userEvent.click(screen.getByRole("button", { name: "Redo" }))
    expect(groups()).toBe(2)
  })

  it("asks before Undo closes a surface with unsaved edits", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(library)
    store.markDirty(P, refOf(library))
    renderBar(`/projects/${P}`)

    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
    const keys = listTabs(useLayoutStore.getState().projects[P].history.present).map((t) =>
      refKey(t.ref),
    )
    expect(keys).toContain(refKey(refOf(library)))
    useDialogStore.setState({ open: null })
  })
})

describe("TitleBar chrome", () => {
  it("shows the logo, the palette trigger and the account menu", async () => {
    renderBar(`/projects/${P}`, <CommandPalette />)
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toHaveAttribute(
      "href",
      "/projects",
    )
    expect(screen.getByRole("button", { name: "Type a command or search…" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Account" })).toBeInTheDocument()
  })

  it("keeps the logo and the account menu on a phone, with no menu button", async () => {
    mobile = true
    renderBar(`/projects/${P}`)
    expect(screen.queryByRole("button", { name: "Menu" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Account" })).toBeInTheDocument()
  })

  it("shows the logo tooltip with the versions", async () => {
    renderBar("/projects")
    await screen.findByRole("button", { name: "Account" })
    await userEvent.hover(screen.getByRole("link", { name: "PyPSA - all projects" }))
    await waitFor(() =>
      expect(document.querySelector('[data-slot="tooltip-content"]')).toHaveTextContent(
        /App .* · PyPSA /,
      ),
    )
  })
})

describe("TitleBar on a global page", () => {
  it("leaves the page name to the card header", () => {
    renderBar("/projects")
    expect(screen.queryByText("All projects")).not.toBeInTheDocument()
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toHaveAttribute(
      "href",
      "/projects",
    )
    for (const name of ["Switch project", "Undo", "Redo", "On stage"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument()
    }
  })
})
