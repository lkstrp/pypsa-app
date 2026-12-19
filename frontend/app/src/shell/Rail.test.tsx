/** The rail and its account menu: entries, tooltips, the flyout toggles, page scope and the mobile menu. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ME, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useThemeStore } from "@/lib/theme"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useLayoutStore } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import { MobileMenu } from "./MobileMenu"
import { Rail } from "./Rail"
import { useShellStore } from "./store"

let http: FetchStub
const PROJECT = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"

const ADMIN = {
  ...ME,
  username: "ada",
  email: "ada@example.com",
  role: "admin" as const,
}
const MEMBER = {
  ...ME,
  username: "bob",
  email: "bob@example.com",
  role: "user" as const,
}

function routeSession(me: typeof ME = ADMIN, version: Partial<typeof VERSION> = {}) {
  http.route("/api/v1/version/", {
    ...VERSION,
    runs_enabled: true,
    ...version,
  })
  http.route("/api/v1/auth/me", me)
}

beforeEach(() => {
  http = stubFetch()
  routeSession()
  localStorage.removeItem("pypsa-version-cache")
  useLayoutStore.setState({ activeProjectId: null, chatOnly: false })
  useShellStore.setState(useShellStore.getInitialState())
  useDialogStore.setState({ open: null })
  useThemeStore.setState({ theme: "system" })
})

afterEach(() => vi.unstubAllGlobals())

const SLOW = { timeout: 15_000 }

function Probe() {
  return <div data-testid="path">{useLocation().pathname}</div>
}

function renderRail(path = "/projects/A", ui = <Rail />) {
  useLayoutStore.setState({
    activeProjectId: path.match(/^\/projects\/([^/]+)/)?.[1] ?? null,
  })
  return renderApp(
    <>
      {ui}
      <Probe />
    </>,
    { route: path, stub: http },
  )
}

const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

const account = () => screen.findByRole("button", { name: "Account" }, { timeout: 5_000 })

describe("Rail", SLOW, () => {
  it("shows its entries on a project", async () => {
    renderRail()
    await account()
    expect(screen.getByRole("link", { name: "PyPSA - all projects" })).toHaveAttribute(
      "href",
      "/projects",
    )
    for (const name of ["Home", "Library", "Activity", "Settings"]) {
      expect(screen.getByRole("button", { name })).toBeInTheDocument()
    }
  })

  it("lists its entries in dock order", async () => {
    routeSession(ADMIN, { feedback_enabled: true })
    renderRail()
    await account()
    const rail = screen.getByRole("navigation", { name: "Rail" })
    const names = [...rail.querySelectorAll("a, button")].map((el) => el.getAttribute("aria-label"))
    expect(names).toEqual([
      "PyPSA - all projects",
      "Home",
      "Library",
      "Activity",
      "Send feedback",
      "Settings",
      "Account",
    ])
  })

  it("names an entry in a tooltip on hover", async () => {
    renderRail()
    await account()
    await userEvent.hover(screen.getByRole("button", { name: "Library" }))
    await waitFor(() => expect(tooltip()).toHaveTextContent("Library"))
  })

  it("shows the version in the logo tooltip", async () => {
    renderRail()
    await account()
    await userEvent.hover(screen.getByRole("link", { name: "PyPSA - all projects" }))
    await waitFor(() => expect(tooltip()).toHaveTextContent(/App .* · PyPSA /))
  })

  it("offers feedback only when enabled", async () => {
    routeSession(ADMIN, { feedback_enabled: false })
    const { unmount } = renderRail()
    await account()
    expect(screen.queryByRole("button", { name: "Send feedback" })).not.toBeInTheDocument()
    unmount()

    routeSession(ADMIN, { feedback_enabled: true })
    renderRail()
    expect(await screen.findByRole("button", { name: "Send feedback" })).toBeInTheDocument()
  })

  it("opens Settings", async () => {
    renderRail()
    await account()
    await userEvent.click(screen.getByRole("button", { name: "Settings" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "settings" })
    const settings = screen.getByRole("button", { name: "Settings" })
    expect(settings).toHaveAttribute("data-active")
    expect(settings).toHaveAttribute("aria-haspopup", "dialog")
    expect(settings).not.toHaveAttribute("aria-expanded")
  })

  it("toggles the Library and Activity flyouts, one at a time", async () => {
    renderRail()
    await account()
    const library = screen.getByRole("button", { name: "Library" })
    const activity = screen.getByRole("button", { name: "Activity" })
    expect(library).toHaveAttribute("aria-expanded", "false")

    await userEvent.click(library)
    expect(library).toHaveAttribute("aria-expanded", "true")
    // The dock variant's active tint keys off data-active, not aria-expanded.
    expect(library).toHaveAttribute("data-active")
    expect(useShellStore.getState().flyout).toBe("library")

    await userEvent.click(activity)
    expect(library).toHaveAttribute("aria-expanded", "false")
    expect(activity).toHaveAttribute("aria-expanded", "true")

    await userEvent.click(activity)
    expect(activity).toHaveAttribute("aria-expanded", "false")
    expect(useShellStore.getState().flyout).toBeNull()
  })

  it.each(["/projects", "/admin/users", "/"])("hides the project group on %s", async (path) => {
    renderRail(path)
    await account()
    for (const name of ["Home", "Library", "Activity"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument()
    }
    expect(screen.getByRole("button", { name: "Settings" })).toBeInTheDocument()
  })

  it("marks Home as current while the empty stage shows", async () => {
    renderRail()
    await account()
    expect(screen.getByRole("button", { name: "Home" })).toHaveAttribute("aria-current", "page")
    expect(screen.getByRole("button", { name: "Library" })).not.toHaveAttribute("aria-current")
  })

  it("does not mark Home as current while chat-only", async () => {
    useLayoutStore.setState({ chatOnly: true })
    renderRail()
    await account()
    expect(screen.getByRole("button", { name: "Home" })).not.toHaveAttribute("aria-current")
  })

  it("marks Home as current when a populated project focuses Home", async () => {
    seedTabs([{ kind: "home", projectId: PROJECT }])
    renderRail(`/projects/${PROJECT}`)
    await account()
    expect(screen.getByRole("button", { name: "Home" })).toHaveAttribute("aria-current", "page")
  })

  it("does nothing on Mod+B", async () => {
    renderRail()
    await account()
    await userEvent.keyboard("{Control>}b{/Control}{Meta>}b{/Meta}")
    expect(useShellStore.getState().flyout).toBeNull()
  })

  it("renders no explorer list", async () => {
    renderRail()
    await account()
    expect(screen.queryByRole("tree")).not.toBeInTheDocument()
    expect(screen.queryByRole("list")).not.toBeInTheDocument()
  })
})

describe("AccountMenu", SLOW, () => {
  it("holds theme, Admin and Sign out for an admin", async () => {
    renderRail()
    await userEvent.click(await account())
    const menu = await screen.findByRole("menu")
    expect(within(menu).getByRole("button", { name: "Dark" })).toBeInTheDocument()
    expect(within(menu).getByRole("menuitem", { name: "Admin" })).toBeInTheDocument()
    expect(within(menu).getByRole("menuitem", { name: "Sign out" })).toBeInTheDocument()
  })

  it("sets the theme", async () => {
    renderRail()
    await userEvent.click(await account())
    const dark = await screen.findByRole("button", { name: "Dark" })
    expect(dark).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(dark)
    expect(useThemeStore.getState().theme).toBe("dark")
    await waitFor(() => expect(dark).toHaveAttribute("aria-pressed", "true"))
    expect(screen.getByRole("button", { name: "Light" })).toHaveAttribute("aria-pressed", "false")
  })

  it("goes to Admin", async () => {
    renderRail()
    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Admin" }))
    expect(screen.getByTestId("path")).toHaveTextContent("/admin")
  })

  it("has no Admin for a non-admin", async () => {
    routeSession(MEMBER)
    renderRail()
    await userEvent.click(await account())
    await screen.findByRole("menu")
    expect(screen.queryByRole("menuitem", { name: "Admin" })).not.toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeInTheDocument()
  })
})

describe("MobileMenu", SLOW, () => {
  it("lists the rail entries", async () => {
    renderRail("/projects/A", <MobileMenu />)
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }))
    const menu = await screen.findByRole("menu")
    for (const name of ["Home", "Library", "Activity", "Settings", "Admin", "Sign out"]) {
      expect(await within(menu).findByRole("menuitem", { name })).toBeInTheDocument()
    }
  })

  it("has no Sign out when auth is off", async () => {
    routeSession(ADMIN, { auth: { ...VERSION.auth, enabled: false } })
    renderRail("/projects/A", <MobileMenu />)
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }))
    const menu = await screen.findByRole("menu")
    await within(menu).findByRole("menuitem", { name: "Settings" })
    expect(within(menu).queryByRole("menuitem", { name: "Sign out" })).not.toBeInTheDocument()
  })

  it("toggles a flyout from the menu", async () => {
    renderRail("/projects/A", <MobileMenu />)
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Library" }))
    expect(useShellStore.getState().flyout).toBe("library")
  })

  it("drops the project group on a global page", async () => {
    renderRail("/projects", <MobileMenu />)
    await userEvent.click(await screen.findByRole("button", { name: "Menu" }))
    await screen.findByRole("menu")
    expect(screen.queryByRole("menuitem", { name: "Library" })).not.toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: "Settings" })).toBeInTheDocument()
  })
})
