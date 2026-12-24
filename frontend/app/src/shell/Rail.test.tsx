/** The desktop rail at the app shell, its entries and the top bar it replaces. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useLayoutStore } from "@/workspace"
import { useDialogStore } from "@/lib/stores/dialogs"
import { isMac } from "@/lib/keys"
import { LIST_META, PROJECT, renderApp, routeProject, stubFetch } from "@/test/query-harness"
import { useShellStore } from "./store"
import { AppShell } from "./AppShell"

const width = window.innerWidth
const matchMedia = window.matchMedia
const mediaListeners = new Set<() => void>()

beforeEach(() => {
  useLayoutStore.setState({ activeProjectId: null })
  useShellStore.setState(useShellStore.getInitialState())
  useDialogStore.setState({ open: null })
  window.matchMedia = (query: string) => ({
    ...matchMedia(query),
    addEventListener: (_: string, listener: unknown) => mediaListeners.add(listener as () => void),
    removeEventListener: (_: string, listener: unknown) =>
      mediaListeners.delete(listener as () => void),
  })
})

afterEach(() => {
  window.innerWidth = width
  window.matchMedia = matchMedia
  mediaListeners.clear()
})

const resize = (to: number) =>
  act(() => {
    window.innerWidth = to
    mediaListeners.forEach((listener) => listener())
  })

function Page() {
  const { pathname } = useLocation()
  return (
    <>
      <div data-testid="path">{pathname}</div>
      <textarea aria-label="Draft" />
    </>
  )
}

function renderShell(route: string) {
  const stub = stubFetch()
  stub.route("/api/v1/projects/", {
    data: [PROJECT],
    meta: { ...LIST_META, count: 1, total: 1 },
  })
  routeProject(stub, PROJECT)
  return renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route path="*" element={<Page />} />
      </Route>
    </Routes>,
    { route, stub },
  )
}

const PROJECT_ROUTE = `/projects/${PROJECT.id}`
const path = () => screen.getByTestId("path").textContent
const rail = () => screen.getByRole("navigation", { name: "Rail" })
const inRail = () => within(rail())
/** Resolves once auth has, which is when the account menu mounts. */
const account = () => screen.findByRole("button", { name: "Account" })
const titleBar = () => document.querySelector('[data-slot="title-bar"]')
const palettes = () => screen.queryAllByPlaceholderText(/search commands/i)
const pressPaletteKey = () =>
  userEvent.keyboard(isMac ? "{Meta>}k{/Meta}" : "{Control>}k{/Control}")

describe("Rail", () => {
  it.each([
    [PROJECT_ROUTE, ["Start", "Switch project", "Search and commands", "Settings", "Account"]],
    ["/projects", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/projects/new", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/admin/users", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
  ])("lists its entries in order at %s, with no top bar", async (route, names) => {
    renderShell(route)
    await account()
    const entries = [...rail().querySelectorAll("a[href], button")]
    expect(entries).toHaveLength(names.length)
    entries.forEach((entry, i) => expect(entry).toHaveAccessibleName(names[i]))
    expect(titleBar()).toBeNull()
  })

  it.each([
    ["/projects", "Projects"],
    ["/projects/new", "Start"],
  ])("marks the link to %s as the current page", async (route, name) => {
    renderShell(route)
    expect(inRail().getByRole("link", { name })).toHaveAttribute("aria-current", "page")
    expect(rail().querySelectorAll("[aria-current]")).toHaveLength(1)
  })

  it("opens Start from the logo and the projects page from its icon", async () => {
    renderShell("/admin/users")
    await userEvent.click(inRail().getByRole("link", { name: "Projects" }))
    expect(path()).toBe("/projects")
    await userEvent.click(inRail().getByRole("link", { name: "Start" }))
    expect(path()).toBe("/projects/new")
  })

  it("shows the app and PyPSA versions under the Start tooltip", async () => {
    renderShell("/projects")
    await account()
    await userEvent.hover(inRail().getByRole("link", { name: "Start" }))
    await waitFor(() =>
      expect(document.querySelector('[data-slot="tooltip-content"]')).toHaveTextContent(
        /Start.*App .*PyPSA /,
      ),
    )
  })

  it("opens the project switcher from the project's letter", async () => {
    renderShell(PROJECT_ROUTE)
    const trigger = inRail().getByRole("button", { name: "Switch project" })
    await waitFor(() => expect(trigger).toHaveTextContent(PROJECT.name[0].toUpperCase()))
    await userEvent.click(trigger)
    expect(await screen.findByRole("button", { name: "Project settings" })).toBeInTheDocument()
  })

  it("keeps the switcher trigger while the project loads", () => {
    renderShell(PROJECT_ROUTE)
    expect(inRail().getByRole("button", { name: "Switch project" })).toBeInTheDocument()
  })

  it("opens the palette from search, which says whether it is open", async () => {
    renderShell("/projects")
    const search = inRail().getByRole("button", { name: "Search and commands" })
    expect(search).toHaveAttribute("aria-haspopup", "dialog")
    expect(search).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(search)
    expect(await screen.findByPlaceholderText(/search commands/i)).toBeInTheDocument()
    expect(search).toHaveAttribute("aria-expanded", "true")
  })

  it("shows no tooltip when closing the palette hands focus back to search", async () => {
    renderShell("/projects")
    const search = inRail().getByRole("button", { name: "Search and commands" })
    const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')
    await userEvent.click(search)
    await userEvent.type(await screen.findByPlaceholderText(/search commands/i), "Open Project")
    await userEvent.unhover(search)
    await waitFor(() => expect(tooltip()).toBeNull())
    await userEvent.keyboard("{Enter}")
    await waitFor(() => expect(search).toHaveFocus())
    expect(tooltip()).toBeNull()
    // Tabbing onto it still names it.
    await userEvent.tab()
    await userEvent.tab({ shift: true })
    await waitFor(() => expect(tooltip()).toHaveTextContent("Search and commands"))
  })

  it("opens the settings dialog and the account menu", async () => {
    renderShell("/projects")
    const trigger = await account()
    await userEvent.click(inRail().getByRole("button", { name: "Settings" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "settings" })
    act(() => useDialogStore.setState({ open: null }))
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument())
    await userEvent.click(trigger)
    expect(await screen.findByRole("menu")).toBeInTheDocument()
  })

  it.each([1024, 500])("opens exactly one palette on the shortcut at %ipx", async (px) => {
    window.innerWidth = px
    renderShell(PROJECT_ROUTE)
    await pressPaletteKey()
    await screen.findByPlaceholderText(/search commands/i)
    expect(palettes()).toHaveLength(1)
  })

  it("gives way to the top bar below md", () => {
    window.innerWidth = 500
    renderShell(PROJECT_ROUTE)
    expect(titleBar()).not.toBeNull()
    expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
  })

  it("keeps a typed draft across the md breakpoint", async () => {
    renderShell("/projects")
    await userEvent.type(screen.getByRole("textbox", { name: "Draft" }), "half a thought")
    resize(500)
    expect(titleBar()).not.toBeNull()
    expect(screen.getByRole("textbox", { name: "Draft" })).toHaveValue("half a thought")
    resize(1024)
    expect(rail()).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Draft" })).toHaveValue("half a thought")
  })
})
