/** The desktop rail at the app shell, its entries and the phone bar that takes its place. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes, useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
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
  const { pathname, search } = useLocation()
  return (
    <>
      <div data-testid="path">{pathname}</div>
      <div data-testid="search">{search}</div>
      <div data-testid="navigation">{useNavigationType()}</div>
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
  stub.route("/api/v1/agent/sessions/", [])
  routeProject(stub, PROJECT)
  const app = renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route path="*" element={<Page />} />
      </Route>
    </Routes>,
    { route, stub },
  )
  return { ...app, stub }
}

const PROJECT_ROUTE = `/projects/${PROJECT.id}`
const path = () => screen.getByTestId("path").textContent
const rail = () => screen.getByRole("navigation", { name: "Rail" })
const inRail = () => within(rail())
/** Resolves once auth has, which is when the account menu mounts. */
const account = () => screen.findByRole("button", { name: "Account" })
const phoneBar = () => screen.queryByRole("banner")
const palettes = () => screen.queryAllByPlaceholderText(/search commands/i)
const pressPaletteKey = () =>
  userEvent.keyboard(isMac ? "{Meta>}k{/Meta}" : "{Control>}k{/Control}")

describe("Rail", () => {
  it.each([
    [
      PROJECT_ROUTE,
      [
        "Start",
        "Switch project",
        "Search and commands",
        "Chats",
        "Explorer",
        "Settings",
        "Account",
      ],
    ],
    ["/projects", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/projects/new", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/admin/users", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/settings", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
    ["/settings/usage", ["Start", "Projects", "Search and commands", "Settings", "Account"]],
  ])("lists its entries in order at %s, with no phone bar", async (route, names) => {
    renderShell(route)
    await account()
    const entries = [...rail().querySelectorAll("a[href], button")]
    expect(entries).toHaveLength(names.length)
    entries.forEach((entry, i) => expect(entry).toHaveAccessibleName(names[i]))
    expect(phoneBar()).not.toBeInTheDocument()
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

  it("links Settings to the page and opens the account menu", async () => {
    renderShell("/projects")
    const trigger = await account()
    const settings = inRail().getByRole("link", { name: "Settings" })
    expect(settings).not.toHaveAttribute("aria-current")
    await userEvent.click(settings)
    expect(path()).toBe("/settings")
    await userEvent.click(trigger)
    expect(await screen.findByRole("menu")).toBeInTheDocument()
  })

  it.each([
    ["/projects", "PUSH"],
    ["/settings/usage", "REPLACE"],
  ])("opens Settings from %s with a history %s", async (route, type) => {
    renderShell(route)
    await userEvent.click(inRail().getByRole("link", { name: "Settings" }))
    expect(path()).toBe("/settings")
    expect(screen.getByTestId("navigation")).toHaveTextContent(type)
  })

  it.each(["/settings", "/settings/usage"])("marks only Settings current at %s", async (route) => {
    renderShell(route)
    await account()
    const marked = [...rail().querySelectorAll('[aria-current="page"]')]
    expect(marked).toHaveLength(1)
    expect(marked[0]).toHaveAccessibleName("Settings")
  })

  it.each([1024, 500])("opens exactly one palette on the shortcut at %ipx", async (px) => {
    window.innerWidth = px
    renderShell(PROJECT_ROUTE)
    await pressPaletteKey()
    await screen.findByPlaceholderText(/search commands/i)
    expect(palettes()).toHaveLength(1)
  })

  it("gives way to the phone bar below md", () => {
    window.innerWidth = 500
    renderShell(PROJECT_ROUTE)
    expect(phoneBar()).toBeInTheDocument()
    expect(screen.queryByRole("navigation", { name: "Rail" })).not.toBeInTheDocument()
  })

  it("keeps a typed draft across the md breakpoint", async () => {
    renderShell("/projects")
    await userEvent.type(screen.getByRole("textbox", { name: "Draft" }), "half a thought")
    resize(500)
    expect(phoneBar()).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Draft" })).toHaveValue("half a thought")
    resize(1024)
    expect(rail()).toBeInTheDocument()
    expect(screen.getByRole("textbox", { name: "Draft" })).toHaveValue("half a thought")
  })

  const view = (name: string) => screen.queryByRole("region", { name })
  const icon = (name: string) => inRail().getByRole("button", { name })

  it("opens a view, switches by the other icon and closes by the same icon", async () => {
    renderShell(`${PROJECT_ROUTE}?tab=x`)
    expect(view("Chats")).toBeNull()
    expect(icon("Chats")).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(icon("Chats"))
    expect(await screen.findByRole("region", { name: "Chats" })).toBeInTheDocument()
    expect(icon("Chats")).toHaveAttribute("aria-expanded", "true")
    const controlled = document.getElementById(icon("Chats").getAttribute("aria-controls")!)
    expect(controlled).toContainElement(view("Chats"))
    expect([path(), screen.getByTestId("search").textContent]).toEqual([PROJECT_ROUTE, "?tab=x"])

    await userEvent.click(icon("Explorer"))
    expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
    expect(view("Chats")).toBeNull()
    expect(icon("Chats")).toHaveAttribute("aria-expanded", "false")

    await userEvent.click(icon("Explorer"))
    expect(view("Explorer")).toBeNull()
  })

  it("closes from the panel and hands focus back to the icon", async () => {
    renderShell(PROJECT_ROUTE)
    await userEvent.click(icon("Chats"))
    await screen.findByRole("region", { name: "Chats" })
    await userEvent.click(screen.getByRole("button", { name: "Close" }))
    expect(view("Chats")).toBeNull()
    expect(icon("Chats")).toHaveFocus()
  })

  it("keeps a failed read inside the panel", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {})
    const stub = renderShell(PROJECT_ROUTE).stub
    stub.route("/api/v1/agent/sessions/", { detail: "Sessions are unavailable" }, 500)
    await userEvent.click(icon("Chats"))
    const panel = await screen.findByRole("region", { name: "Chats" })
    expect(await within(panel).findByText("Sessions are unavailable")).toBeInTheDocument()
    expect(rail()).toBeInTheDocument()
    expect(within(panel).getByRole("button", { name: "Close" })).toBeInTheDocument()
  })

  it("restores the view remembered for the project on screen", async () => {
    useShellStore.setState({ views: { other: "explorer", [PROJECT.id]: "chats" } })
    renderShell(PROJECT_ROUTE)
    expect(await screen.findByRole("region", { name: "Chats" })).toBeInTheDocument()
    expect(icon("Chats")).toHaveAttribute("aria-expanded", "true")
    expect(view("Explorer")).toBeNull()
  })

  it.each(["/projects", "/projects/new", "/admin/users"])("has no view buttons at %s", (route) => {
    useShellStore.setState({ views: { [PROJECT.id]: "chats" } })
    renderShell(route)
    expect(inRail().queryByRole("button", { name: /^(Chats|Explorer)$/ })).toBeNull()
    expect(view("Chats")).toBeNull()
  })
})
