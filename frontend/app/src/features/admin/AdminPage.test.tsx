/**
 * Route-level wiring only, an admin visiting /admin/models sees the Models
 * tab. AgentModelsPanel's own behaviour is exercised in its own test file.
 */
import { Route, Routes } from "react-router"
import { screen, waitFor, within } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import userEvent from "@testing-library/user-event"
import { LIST_META, ME, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/lib/stores/dialogs"
import AdminPage from "./AdminPage"

const ADMIN = { ...ME, role: "admin" as const }

const routeModels = (http: FetchStub) => {
  http.route("/api/v1/settings/instance", { categories: [], fields: [] })
  http.route("/api/v1/settings/agent-models", {
    error: null,
    bootstrap_refusal: null,
    models: [],
  })
}
const routeUsers = (http: FetchStub) =>
  http.route("/api/v1/admin/users", {
    data: [],
    meta: { ...LIST_META, limit: 200 },
  })

function renderAt(
  path: string,
  routes?: (http: FetchStub) => void,
  version: typeof VERSION = VERSION,
): FetchStub {
  const http = stubFetch()
  routes?.(http)
  renderApp(
    <Routes>
      <Route path="admin/:resource" element={<AdminPage />} />
    </Routes>,
    { stub: http, route: path, auth: { me: ADMIN, version } },
  )
  return http
}

describe("AdminPage", () => {
  it("shows a skeleton, not an empty document, while auth is loading", async () => {
    const http = stubFetch()
    http.route("/api/v1/auth/me", () => new Promise(() => {}))
    http.route("/api/v1/version/", VERSION)
    const { container } = renderApp(
      <Routes>
        <Route path="admin/:resource" element={<AdminPage />} />
      </Routes>,
      { stub: http, route: "/admin/users" },
    )
    await waitFor(() => expect(container.querySelector('[data-slot="skeleton"]')).not.toBeNull())
    expect(screen.getByRole("tablist", { name: "Resources" })).toBeInTheDocument()
    expect(container.querySelector("table")).not.toBeNull()
    expect(screen.queryByText(/access denied/i)).not.toBeInTheDocument()
  })

  it("renders a failing tab's server detail through the boundary, and retry refetches", async () => {
    const http = renderAt("/admin/users", (h) =>
      h.route("/api/v1/admin/users", { detail: "User store is down" }, 500),
    )
    expect(await screen.findByText("User store is down")).toBeInTheDocument()

    routeUsers(http)
    await userEvent.click(screen.getByRole("button", { name: /^retry$/i }))
    expect(await screen.findByText("No users.")).toBeInTheDocument()
    expect(screen.queryByText("User store is down")).not.toBeInTheDocument()
  })

  it("renders the Models tab at /admin/models", async () => {
    renderAt("/admin/models", routeModels)
    expect(await screen.findByLabelText("Base URL")).toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Models" })).toHaveAttribute("aria-selected", "true")
  })

  it("shows the Settings tab for the admin_page capability", async () => {
    renderAt("/admin/settings", routeModels, {
      ...VERSION,
      instance_settings: "admin_page",
    })
    expect(await screen.findByRole("tab", { name: "Settings" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
  })

  it("hides the Settings tab without the capability and falls back to users", async () => {
    renderAt("/admin/settings", routeUsers)
    await screen.findByRole("tab", { name: "Users" })
    expect(screen.queryByRole("tab", { name: "Settings" })).not.toBeInTheDocument()
    expect(screen.getByRole("tab", { name: "Users" })).toHaveAttribute("aria-selected", "true")
  })

  it("lists the resource bar from Users through Usage and marks the routed one selected", async () => {
    renderAt("/admin/models", routeModels)
    await screen.findByLabelText("Base URL")
    const tabs = within(screen.getByRole("tablist", { name: "Resources" }))
      .getAllByRole("tab")
      .map((tab) => tab.textContent)
    expect(tabs).toEqual(["Users", "Projects", "Runs", "Backends", "Sessions", "Models", "Usage"])
    expect(screen.getByRole("tab", { name: "Models" })).toHaveAttribute("aria-selected", "true")
  })

  it("falls back to Users on the withdrawn /admin/networks resource", async () => {
    renderAt("/admin/networks", routeUsers)
    expect(await screen.findByRole("tab", { name: "Users" })).toHaveAttribute(
      "aria-selected",
      "true",
    )
    expect(screen.queryByRole("tab", { name: "Networks" })).not.toBeInTheDocument()
  })

  it("navigates to /admin/runs and renders the Runs tab when Runs is clicked", async () => {
    const http = renderAt("/admin/users", routeUsers)
    http.route("/api/v1/admin/runs", { data: [], meta: LIST_META })
    http.route("/api/v1/admin/backends", [])
    // The Users tab's action only exists once auth has settled and the real nav is up.
    await screen.findByRole("button", { name: "Create user" })
    await userEvent.click(screen.getByRole("tab", { name: "Runs" }))
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Runs" })).toHaveAttribute("aria-selected", "true"),
    )
    expect(await screen.findByText("No runs on this server.")).toBeInTheDocument()
  })

  it("shows all eight tabs to an admin when Settings lives on the admin page", async () => {
    renderAt("/admin/users", routeUsers, {
      ...VERSION,
      instance_settings: "admin_page",
    })
    await screen.findByRole("tab", { name: "Settings" })
    const tabs = within(screen.getByRole("tablist", { name: "Resources" })).getAllByRole("tab")
    expect(tabs.map((t) => t.textContent)).toEqual([
      "Users",
      "Projects",
      "Runs",
      "Backends",
      "Sessions",
      "Models",
      "Settings",
      "Usage",
    ])
  })

  it("sets the document title from the section", async () => {
    renderAt("/admin/runs", (h) => {
      h.route("/api/v1/admin/runs", { data: [], meta: LIST_META })
      h.route("/api/v1/admin/backends", [])
    })
    await screen.findByRole("tab", { name: "Runs" })
    await waitFor(() => expect(document.title).toBe("Admin · Runs · PyPSA App"))
  })

  it("puts Create user in the header row beside the path and opens its dialog", async () => {
    renderAt("/admin/users", routeUsers)
    const button = await screen.findByRole("button", { name: "Create user" })
    const header = button.closest('[data-slot="shell-card-header"]') as HTMLElement
    expect(header).not.toBeNull()
    expect(within(header).getByRole("navigation", { name: "Breadcrumb" })).toBeInTheDocument()
    await userEvent.click(button)
    expect(useDialogStore.getState().open).toEqual({ kind: "create-user" })
  })

  it("shows the Admin > resource path in the card header", async () => {
    renderAt("/admin/models", routeModels)
    await screen.findByLabelText("Base URL")
    const path = screen.getByRole("navigation", { name: "Breadcrumb" })
    expect(path).toHaveTextContent("Admin")
    expect(path).toHaveTextContent("Models")
  })

  it("renders the resource nav as a vertical list in the card body", async () => {
    renderAt("/admin/users", routeUsers)
    const list = await screen.findByRole("tablist", { name: "Resources" })
    expect(list).toHaveAttribute("aria-orientation", "vertical")
    expect(list.closest('[data-slot="shell-card-header"]')).toBeNull()
  })

  it("shows Access denied to a non-admin", async () => {
    const http = stubFetch()
    renderApp(
      <Routes>
        <Route path="admin/:resource" element={<AdminPage />} />
      </Routes>,
      { stub: http, route: "/admin/users", auth: { me: ME, version: VERSION } },
    )
    expect(await screen.findByText("Access denied")).toBeInTheDocument()
    expect(screen.getByText("You do not have access to administration.")).toBeInTheDocument()
    expect(screen.queryByRole("tablist", { name: "Resources" })).not.toBeInTheDocument()
  })
})
