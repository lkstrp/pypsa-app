/** Tests of the Settings page at its route. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useEffect, type ReactNode } from "react"
import { Route, Routes, useLocation, useNavigate, type NavigateFunction } from "react-router"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useAuth } from "@/lib/stores/auth"
import { settingsPath, type SettingsSectionId } from "@/lib/settings-sections"
import { apiRequests, renderApp, stubFetch, VERSION, type FetchStub } from "@/test/query-harness"
import {
  groupSections,
  SETTINGS_GROUPS,
  SETTINGS_SECTIONS,
  useLastSettingsSection,
} from "./sections"
import SettingsPage from "./SettingsPage"
import "@/test/jsdom-shims"

const LOCAL = {
  ...VERSION,
  model_management: "settings_page" as const,
  auth: { ...VERSION.auth, enabled: false },
}
const SERVER_AUTH = VERSION
const SERVER_NO_AUTH = {
  ...VERSION,
  auth: { ...VERSION.auth, enabled: false },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useLastSettingsSection.setState({ last: null })
  localStorage.clear()
})

/** Mounts the route only once auth settles, as the shell does. */
function Ready({ children }: { children: ReactNode }) {
  const { mode } = useAuth()
  if (mode === "loading") return null
  return <div data-testid="ready">{children}</div>
}

let navigate: NavigateFunction

/** The router's address, and its navigate for the test to drive. */
function Probe() {
  const nav = useNavigate()
  useEffect(() => void (navigate = nav), [nav])
  return <div data-testid="location">{useLocation().pathname}</div>
}

const location = () => screen.getByTestId("location").textContent
const go = (to: string) => act(async () => void (await navigate(to)))
const back = () => act(async () => void (await navigate(-1)))

async function setup(version: typeof VERSION) {
  http.route("/api/v1/settings/instance", { categories: [], fields: [] })
  const empty = { error: null, bootstrap_refusal: null, models: [] }
  http.route("/api/v1/settings/agent-models", empty)
  http.route("/api/v1/settings/agent-models/refresh", empty)
  http.route("/api/v1/me/wallet", { currency: "EUR", gating: false })
  http.route("/api/v1/me/usage", {
    currency: "EUR",
    month: "2026-12",
    first_month: null,
    priced: true,
    total: 0,
    daily: [],
    meters: [],
    projects: [],
  })
  renderApp(
    <Ready>
      <Routes>
        <Route path="elsewhere" element={<p>Elsewhere</p>} />
        <Route path="settings/:section?" element={<SettingsPage />} />
      </Routes>
      <Probe />
    </Ready>,
    { stub: http, route: "/elsewhere", auth: { version } },
  )
  await screen.findByTestId("ready")
}

/** Goes to Settings from another page and returns the settled page. */
async function open(section?: SettingsSectionId) {
  await go(settingsPath(section))
  await screen.findByRole("tablist", { name: "Settings sections" })
  return document.body
}

const sectionLabels = (page: HTMLElement) =>
  within(within(page).getByRole("tablist", { name: "Settings sections" }))
    .getAllByRole("tab")
    .map((b) => b.textContent)

const currentSection = (page: HTMLElement) =>
  within(page).getByRole("tab", { selected: true }).textContent

describe("SettingsPage sections", () => {
  it("lists the Instance section only for settings_page", async () => {
    await setup({ ...LOCAL, instance_settings: "settings_page" as const })
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Shortcuts",
      "Usage",
      "Instance",
      "Assistant model",
      "About",
    ])
  })

  it("omits Instance when the capability is admin_page", async () => {
    await setup({ ...LOCAL, instance_settings: "admin_page" as const })
    expect(sectionLabels(await open())).not.toContain("Instance")
  })

  it("lists General, Shortcuts, Assistant model, Usage and About without auth", async () => {
    await setup(LOCAL)
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Shortcuts",
      "Usage",
      "Assistant model",
      "About",
    ])
  })

  it("lists General, Shortcuts, Account, Usage and About in server mode with auth on", async () => {
    await setup(SERVER_AUTH)
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Shortcuts",
      "Account",
      "Usage",
      "About",
    ])
  })

  it("lists General, Shortcuts, Usage and About in server mode with auth off", async () => {
    await setup(SERVER_NO_AUTH)
    expect(sectionLabels(await open())).toEqual(["General", "Shortcuts", "Usage", "About"])
  })

  // The gates follow the capabilities, not the deployment mode.
  it("lists Assistant model and Account on a server that manages models in Settings", async () => {
    await setup({ ...SERVER_AUTH, model_management: "settings_page" })
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Shortcuts",
      "Account",
      "Usage",
      "Assistant model",
      "About",
    ])
  })

  it("omits Assistant model in local mode when the user may not manage models", async () => {
    await setup({ ...LOCAL, mode: "local", model_management: null })
    expect(sectionLabels(await open())).toEqual(["General", "Shortcuts", "Usage", "About"])
  })

  it("omits Assistant model when models are managed on the admin page", async () => {
    await setup({ ...SERVER_AUTH, model_management: "admin_page" })
    expect(sectionLabels(await open())).toEqual([
      "General",
      "Shortcuts",
      "Account",
      "Usage",
      "About",
    ])
  })

  it("swaps the pane to the assistant model panel when models are managed in Settings", async () => {
    await setup(LOCAL)
    const page = await open()
    expect(within(page).getByRole("group", { name: "Theme" })).toBeInTheDocument()
    await userEvent.click(within(page).getByRole("tab", { name: "Assistant model" }))
    expect(await within(page).findByLabelText("Base URL")).toBeInTheDocument()
    expect(within(page).queryByRole("group", { name: "Theme" })).toBeNull()
  })

  it("swaps the pane to the change-password form", async () => {
    await setup(SERVER_AUTH)
    const page = await open()
    await userEvent.click(within(page).getByRole("tab", { name: "Account" }))
    expect(within(page).getByLabelText("Current password")).toBeInTheDocument()
    expect(within(page).getByLabelText("Confirm new password")).toBeInTheDocument()
  })

  it("never offers the assistant model panel without the settings-page capability", async () => {
    await setup(SERVER_NO_AUTH)
    const page = await open()
    expect(within(page).queryByRole("tab", { name: "Assistant model" })).toBeNull()
    expect(within(page).queryByLabelText("Base URL")).toBeNull()
  })
})

describe("SettingsPage rail groups", () => {
  const rail = (page: HTMLElement) =>
    within(page).getByRole("tablist", { name: "Settings sections" })

  it("shows You and This installation with their sections", async () => {
    await setup({ ...LOCAL, instance_settings: "settings_page" as const })
    const list = rail(await open())
    expect(list).toHaveTextContent(
      /^You\s*General\s*Shortcuts\s*Usage\s*This installation\s*Instance\s*Assistant model\s*About$/,
    )
  })

  it("lists only About under This installation when instance settings and models are off", async () => {
    await setup({ ...SERVER_NO_AUTH, model_management: null })
    const list = rail(await open())
    expect(list).toHaveTextContent(/This installation\s*About$/)
    expect(list).not.toHaveTextContent("Instance")
  })

  it("renders no label for a group with no available section", () => {
    const groups = groupSections(SETTINGS_SECTIONS.filter((s) => s.group === "you"))
    expect(groups.map((g) => g.label)).toEqual(["You"])
    expect(SETTINGS_GROUPS.map((g) => g.label)).toEqual(["You", "This installation"])
  })

  it("keeps one arrow-key order across both groups", async () => {
    await setup(LOCAL)
    const page = await open("usage")
    within(page).getByRole("tab", { selected: true }).focus()
    await userEvent.keyboard("{ArrowDown}")
    expect(document.activeElement).toHaveTextContent("Assistant model")
  })

  it("sets the theme from the General card", async () => {
    await setup(LOCAL)
    const page = await open()
    await userEvent.click(within(page).getByRole("button", { name: "Dark" }))
    expect(document.documentElement).toHaveClass("dark")
  })
})

describe("SettingsPage tabs", () => {
  it("has no Assistant tab and selects the requested section", async () => {
    await setup(LOCAL)
    const page = await open("about")
    expect(within(page).queryByRole("tab", { name: "Assistant" })).toBeNull()
    expect(within(page).getByRole("tab", { name: "About" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("records the chosen tab as the last section", async () => {
    await setup(LOCAL)
    const page = await open()
    await userEvent.click(within(page).getByRole("tab", { name: "Usage" }))
    expect(useLastSettingsSection.getState().last).toBe("usage")
  })
})

describe("SettingsPage usage section", () => {
  it("opens on Usage at /settings/usage", async () => {
    await setup(SERVER_AUTH)
    const page = await open("usage")
    expect(currentSection(page)).toBe("Usage")
    expect(await within(page).findByText("No usage in this month.")).toBeInTheDocument()
  })
})

describe("SettingsPage account section", () => {
  it("flags a short non-matching confirmation as a mismatch, not a length problem", async () => {
    await setup(SERVER_AUTH)
    const page = await open()
    await userEvent.click(within(page).getByRole("tab", { name: "Account" }))
    await userEvent.type(within(page).getByLabelText("New password"), "a few plain words")
    const confirm = within(page).getByLabelText("Confirm new password")
    await userEvent.type(confirm, "abc")
    expect(within(page).getByText("Passwords do not match.")).toBeInTheDocument()
    expect(confirm).toHaveAttribute("aria-invalid", "true")
    expect(confirm.closest("[data-slot=field]")).not.toHaveTextContent(
      "At least 15 characters. A few words work well.",
    )
  })

  it("confirms a password change inline, staying on the page, and clears it on the next edit", async () => {
    await setup(SERVER_AUTH)
    http.route("/api/v1/auth/password", () => new Response(null, { status: 204 }))
    const page = await open("account")
    await userEvent.type(within(page).getByLabelText("Current password"), "12345678")
    await userEvent.type(within(page).getByLabelText("New password"), "a few plain words")
    await userEvent.type(within(page).getByLabelText("Confirm new password"), "a few plain words")
    await userEvent.click(within(page).getByRole("button", { name: "Change password" }))

    expect(apiRequests(http).find((r) => r.path === "/api/v1/auth/password")?.body).toEqual({
      current_password: "12345678",
      new_password: "a few plain words",
    })
    expect(await within(page).findByRole("status")).toHaveTextContent("Password changed.")
    expect(location()).toBe("/settings/account")
    await userEvent.type(within(page).getByLabelText("Current password"), "x")
    expect(within(page).queryByRole("status")).toBeNull()
  })
})

describe("SettingsPage opening section", () => {
  it("opens at General the first time, under its own address", async () => {
    await setup(LOCAL)
    expect(currentSection(await open())).toBe("General")
    expect(location()).toBe("/settings/general")
  })

  it("reopens bare /settings at the last section used", async () => {
    await setup(LOCAL)
    const page = await open()
    await userEvent.click(within(page).getByRole("tab", { name: "About" }))
    await go("/elsewhere")

    expect(currentSection(await open())).toBe("About")
    expect(location()).toBe("/settings/about")
  })

  it("opens at an explicit section over the last one", async () => {
    await setup(LOCAL)
    useLastSettingsSection.setState({ last: "about" })
    const page = await open("assistant-model")
    expect(currentSection(page)).toBe("Assistant model")
    expect(await within(page).findByLabelText("Base URL")).toBeInTheDocument()
    expect(useLastSettingsSection.getState().last).toBe("assistant-model")
  })

  it("opens at Shortcuts when asked, as the shortcut list's Customize does", async () => {
    await setup(LOCAL)
    const page = await open("shortcuts")
    expect(currentSection(page)).toBe("Shortcuts")
    expect(within(page).getByRole("button", { name: "Reset all" })).toBeInTheDocument()
  })

  it.each([
    ["a section this mode doesn't offer", "/settings/assistant-model"],
    ["an unknown section", "/settings/nonsense"],
  ])("replaces %s with General", async (_, path) => {
    await setup(SERVER_AUTH)
    useLastSettingsSection.setState({ last: "about" })
    await go(path)
    expect(currentSection(document.body)).toBe("General")
    expect(location()).toBe("/settings/general")
    await back()
    expect(location()).toBe("/elsewhere")
  })
})

describe("SettingsPage", () => {
  it("is one card headed by the section, and no dialog", async () => {
    await setup(LOCAL)
    const page = await open("about")
    expect(page.querySelectorAll('[data-slot="shell-card"]')).toHaveLength(1)
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("About")
    expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toHaveTextContent("Settings")
    expect(screen.getAllByRole("heading")).toHaveLength(1)
    expect(screen.getByText("Build and session details.")).toBeInTheDocument()
    expect(screen.queryByRole("dialog")).toBeNull()
    await waitFor(() => expect(document.title).toBe("Settings · About · PyPSA App"))
  })

  it("puts the picked section in the URL, and one Back leaves Settings", async () => {
    await setup(LOCAL)
    const page = await open()
    await userEvent.click(within(page).getByRole("tab", { name: "Usage" }))
    expect(location()).toBe("/settings/usage")
    await userEvent.click(within(page).getByRole("tab", { name: "About" }))
    expect(location()).toBe("/settings/about")
    await back()
    expect(location()).toBe("/elsewhere")
  })
})

describe("SettingsPage section list orientation", () => {
  const width = window.innerWidth
  afterEach(() => {
    window.innerWidth = width
  })

  const tablist = (page: HTMLElement) =>
    within(page).getByRole("tablist", { name: "Settings sections" })

  it("is vertical beside the pane", async () => {
    window.innerWidth = 1280
    await setup(LOCAL)
    expect(tablist(await open())).toHaveAttribute("aria-orientation", "vertical")
  })

  it("is horizontal on a phone, where the list lays out as a row, and moves with ArrowRight", async () => {
    window.innerWidth = 500
    await setup(LOCAL)
    const page = await open()
    // Horizontal is the tablist default, so Base UI leaves the attribute off.
    expect(tablist(page)).not.toHaveAttribute("aria-orientation", "vertical")
    within(page).getByRole("tab", { selected: true }).focus()
    await userEvent.keyboard("{ArrowRight}")
    expect(document.activeElement).toHaveTextContent("Shortcuts")
  })
})
