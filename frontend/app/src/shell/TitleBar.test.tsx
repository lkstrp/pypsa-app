/** The top bar below md, with project controls only on a project page. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { listTabs, refKey } from "@/workspace/layout/model"
import { refOf, useLayoutStore } from "@/workspace"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import { LIST_META, PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { useShellStore } from "./store"
import { TitleBar } from "./TitleBar"

vi.mock("@/lib/hooks/use-mobile", () => ({
  useIsMobile: () => true,
  isMobileViewport: () => true,
}))

const P = PROJECT.id
const home = { kind: "home", projectId: P } as const
const map = { kind: "map", mapId: "m1", projectId: P } as const

const tabs = () =>
  listTabs(useLayoutStore.getState().projects[P].history.present).map((t) => refKey(t.ref))

function renderBar(route: string) {
  const stub = stubFetch()
  stub.route("/api/v1/projects/", { data: [PROJECT], meta: { ...LIST_META, count: 1, total: 1 } })
  routeProject(stub, PROJECT)
  return renderApp(<TitleBar />, { route, stub })
}

beforeEach(() => {
  useShellStore.setState(useShellStore.getInitialState())
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject(P)
})

describe("TitleBar on a project page", () => {
  it("shows the project name as the switcher, and On stage", async () => {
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

  it("hides undo and redo on a fresh history", async () => {
    renderBar(`/projects/${P}`)
    expect(await screen.findByRole("button", { name: "On stage" })).toBeInTheDocument()
    expect(await screen.findByRole("button", { name: "Account" })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Redo" })).not.toBeInTheDocument()
  })

  it("keeps undo and redo", async () => {
    const store = useLayoutStore.getState()
    store.open(home)
    store.open(map)
    renderBar(`/projects/${P}`)

    await userEvent.click(await screen.findByRole("button", { name: "Undo" }))
    await userEvent.click(screen.getByRole("button", { name: "Redo" }))
    expect(tabs()).toContain(refKey(refOf(map)))
  })
})

describe("TitleBar chrome", () => {
  it("shows the logo, the palette button and the account menu, with no menu button", async () => {
    renderBar(`/projects/${P}`)
    expect(screen.queryByRole("button", { name: "Menu" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toHaveAttribute(
      "href",
      "/projects",
    )
    expect(await screen.findByRole("button", { name: "Account" })).toBeInTheDocument()
  })

  it("toggles the palette from its button, which says whether it is open", async () => {
    renderBar(`/projects/${P}`)
    const button = screen.getByRole("button", { name: "Type a command or search…" })
    expect(button).toHaveAttribute("aria-haspopup", "dialog")
    expect(button).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(button)
    expect(useShellStore.getState().paletteOpen).toBe(true)
    expect(button).toHaveAttribute("aria-expanded", "true")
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
