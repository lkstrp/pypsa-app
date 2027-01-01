/** The account menu, with its items, theme, Admin, balance and feedback. */
import { cleanup, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation, useNavigationType } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { ME, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useThemeStore } from "@/lib/theme"
import { useDialogStore } from "@/lib/stores/dialogs"
import { useLayoutStore } from "@/workspace"
import { AccountMenu } from "./AccountMenu"
import { useShellStore } from "./store"

let http: FetchStub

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
  return (
    <>
      <div data-testid="path">{useLocation().pathname}</div>
      <div data-testid="navigation">{useNavigationType()}</div>
    </>
  )
}

function renderMenu(path = "/projects/A", ui = <AccountMenu />) {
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

const account = () => screen.findByRole("button", { name: /^Account/ }, { timeout: 5_000 })

describe("AccountMenu", SLOW, () => {
  it("lists Settings, feedback, Admin and Sign out in order, each with an icon, beside the theme", async () => {
    routeSession(ADMIN, { feedback_enabled: true })
    renderMenu()
    const trigger = await account()
    expect(trigger).toHaveAttribute("aria-expanded", "false")
    await userEvent.click(trigger)
    const menu = await screen.findByRole("menu")
    expect(trigger).toHaveAttribute("aria-expanded", "true")
    const items = within(menu).getAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual([
      "Settings",
      "Send feedback",
      "Admin",
      "Sign out",
    ])
    for (const item of items) expect(item.querySelector("svg"), item.textContent).not.toBeNull()
    expect(within(menu).getByRole("button", { name: "Dark" })).toBeInTheDocument()
  })

  it("opens Settings", async () => {
    renderMenu()
    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Settings" }))
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/settings$/)
  })

  it("replaces the history entry when opened from within Settings", async () => {
    renderMenu("/settings/usage")
    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Settings" }))
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/settings$/)
    expect(screen.getByTestId("navigation")).toHaveTextContent("REPLACE")
  })

  it("offers feedback only when enabled", async () => {
    routeSession(ADMIN, { feedback_enabled: false })
    const { unmount } = renderMenu()
    await userEvent.click(await account())
    await screen.findByRole("menu")
    expect(screen.queryByRole("menuitem", { name: "Send feedback" })).not.toBeInTheDocument()
    unmount()

    routeSession(ADMIN, { feedback_enabled: true })
    renderMenu()
    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Send feedback" }))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "feedback" })
  })

  describe("balance row", () => {
    const WALLET = {
      currency: "EUR",
      gating: true,
      balance: 50_000_000,
      monthly_credit: 100_000_000,
      no_limit: false,
    }
    const route = (wallet: Partial<typeof WALLET> | null, billing = true) => {
      routeSession(ADMIN, { billing })
      if (wallet) http.route("/api/v1/me/wallet", { ...WALLET, ...wallet })
      else http.route("/api/v1/me/wallet", { detail: "boom" }, 500)
    }
    const open = async () => {
      renderMenu()
      await userEvent.click(await account())
      return screen.findByRole("menu")
    }

    it("is muted above 10% of the monthly credit and opens Usage", async () => {
      route({})
      const menu = await open()
      const row = await within(menu).findByRole("menuitem", { name: /Balance · 50\.00 EUR/ })
      expect(row.querySelector("svg")).toHaveClass("text-muted-foreground")
      await userEvent.click(row)
      expect(screen.getByTestId("path")).toHaveTextContent(/^\/settings\/usage$/)
    })

    it("warns below 10% of the monthly credit", async () => {
      route({ balance: 5_000_000 })
      const row = await within(await open()).findByRole("menuitem", { name: /Balance · 5\.00 EUR/ })
      expect(row.querySelector("svg")).toHaveClass("text-warning")
    })

    it("reads Out of credit in destructive at zero", async () => {
      route({ balance: 0 })
      const row = await within(await open()).findByRole("menuitem", { name: /Out of credit/ })
      expect(row.querySelector("svg")).toHaveClass("text-destructive")
    })

    it("marks the trigger with the tone below 10% and at zero, not when muted", async () => {
      const dot = async () => (await account()).querySelector("[data-slot=balance-dot]")
      const named = (name: string) => screen.findByRole("button", { name }, { timeout: 5_000 })
      route({ balance: 5_000_000 })
      const first = renderMenu()
      const low = await named("Account, Balance · 5.00 EUR")
      expect(low.querySelector("[data-slot=balance-dot]")).toHaveClass("text-warning")
      first.unmount()

      route({ balance: 0 })
      renderMenu()
      const out = await named("Account, Out of credit")
      expect(out.querySelector("[data-slot=balance-dot]")).toHaveClass("text-destructive")
      cleanup()

      route({})
      renderMenu()
      await userEvent.click(await account())
      await within(await screen.findByRole("menu")).findByRole("menuitem", { name: /Balance/ })
      expect(await dot()).toBeNull()
    })

    it("shows no row, dot or warning for a wallet without a limit", async () => {
      route({ balance: -500_000_000, no_limit: true })
      const menu = await open()
      await new Promise((res) => setTimeout(res, 100))
      expect(http.requests.some((r) => r.url.includes("/me/wallet"))).toBe(true)
      expect(within(menu).queryByRole("menuitem", { name: /Balance|Out of credit/ })).toBeNull()
      const trigger = document.querySelector("[aria-label^=Account]")
      expect(trigger).toHaveAttribute("aria-label", "Account")
      expect(document.querySelector("[data-slot=balance-dot]")).toBeNull()
    })

    it("is absent when billing is off", async () => {
      route({}, false)
      const menu = await open()
      expect(within(menu).queryByRole("menuitem", { name: /Balance/ })).toBeNull()
      expect(http.requests.some((r) => r.url.includes("/me/wallet"))).toBe(false)
    })

    it("is absent when the wallet read fails", async () => {
      route(null)
      const menu = await open()
      await new Promise((res) => setTimeout(res, 100))
      expect(within(menu).queryByRole("menuitem", { name: /Balance|Out of credit/ })).toBeNull()
    })
  })

  it("sets the theme", async () => {
    renderMenu()
    await userEvent.click(await account())
    const dark = await screen.findByRole("button", { name: "Dark" })
    expect(dark).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(dark)
    expect(useThemeStore.getState().theme).toBe("dark")
    await waitFor(() => expect(dark).toHaveAttribute("aria-pressed", "true"))
    expect(screen.getByRole("button", { name: "Light" })).toHaveAttribute("aria-pressed", "false")
  })

  it("goes to Admin", async () => {
    renderMenu()
    await userEvent.click(await account())
    await userEvent.click(await screen.findByRole("menuitem", { name: "Admin" }))
    expect(screen.getByTestId("path")).toHaveTextContent("/admin")
  })

  it("offers Settings, feedback and the theme without a user in local mode", async () => {
    routeSession(ADMIN, {
      auth_enabled: false,
      auth: { ...VERSION.auth, enabled: false },
      feedback_enabled: true,
    })
    renderMenu()
    await userEvent.click(await account())
    const menu = await screen.findByRole("menu")
    expect(within(menu).getByRole("menuitem", { name: "Settings" })).toBeInTheDocument()
    expect(within(menu).getByRole("menuitem", { name: "Send feedback" })).toBeInTheDocument()
    expect(within(menu).getByRole("button", { name: "Dark" })).toBeInTheDocument()
    expect(within(menu).queryByRole("menuitem", { name: "Sign out" })).not.toBeInTheDocument()
  })

  it("has no Admin for a non-admin", async () => {
    routeSession(MEMBER)
    renderMenu()
    await userEvent.click(await account())
    await screen.findByRole("menu")
    expect(screen.queryByRole("menuitem", { name: "Admin" })).not.toBeInTheDocument()
    expect(screen.getByRole("menuitem", { name: "Sign out" })).toBeInTheDocument()
  })

  it.each([
    ["the server confirms", 204],
    ["the server fails", 500],
  ])("drops the loaded data and leaves for the login page when %s", async (_when, status) => {
    http.route("/api/v1/auth/logout", status === 204 ? null : { detail: "boom" }, status)
    const replace = vi.fn()
    vi.stubGlobal("location", { ...window.location, replace })
    const { client } = renderMenu()
    await userEvent.click(await account())
    client.setQueryData(["projects", "secret"], { name: "Secret" })
    expect(localStorage.getItem("pypsa-signed-in-user")).not.toBeNull()

    await userEvent.click(await screen.findByRole("menuitem", { name: "Sign out" }))
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"))
    expect(replace).toHaveBeenCalledTimes(1)
    expect(client.getQueryData(["projects", "secret"])).toBeUndefined()
    expect(client.getQueryData(["auth", "me"])).toBeUndefined()
    expect(localStorage.getItem("pypsa-signed-in-user")).toBeNull()
  })
})
