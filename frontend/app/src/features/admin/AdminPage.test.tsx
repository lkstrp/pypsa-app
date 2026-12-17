/**
 * Route-level wiring only, an admin visiting /admin/models sees the Models
 * tab. AgentModelsPanel's own behaviour is exercised in its own test file.
 */
import { Route, Routes } from "react-router"
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import userEvent from "@testing-library/user-event"
import { LIST_META, ME, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import AdminPage from "./AdminPage"

const ADMIN = { ...ME, role: "admin" as const }

const routeModels = (http: FetchStub) => {
  http.route("/api/v1/settings/instance", { categories: [], fields: [] })
  http.route("/api/v1/settings/agent-models", { error: null, bootstrap_refusal: null, models: [] })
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
    expect(screen.queryByRole("group", { name: "Resources" })).not.toBeInTheDocument()
    expect(screen.queryByText(/admin access/i)).not.toBeInTheDocument()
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
    expect(screen.getByRole("button", { name: "Models" })).toHaveAttribute("aria-pressed", "true")
  })

  it("shows the Settings tab for the admin_page capability", async () => {
    renderAt("/admin/settings", routeModels, { ...VERSION, instance_settings: "admin_page" })
    expect(await screen.findByRole("button", { name: "Settings" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("hides the Settings tab without the capability and falls back to users", async () => {
    renderAt("/admin/settings", routeUsers)
    await screen.findByRole("button", { name: "Users" })
    expect(screen.queryByRole("button", { name: "Settings" })).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Users" })).toHaveAttribute("aria-pressed", "true")
  })

  it("lists the resource bar from Users through Usage and marks the routed one selected", async () => {
    renderAt("/admin/models", routeModels)
    await screen.findByLabelText("Base URL")
    const tabs = screen
      .getAllByRole("button", { name: /^(Users|Projects|Runs|Backends|Sessions|Models|Usage)$/ })
      .map((tab) => tab.textContent)
    expect(tabs).toEqual(["Users", "Projects", "Runs", "Backends", "Sessions", "Models", "Usage"])
    expect(screen.getByRole("button", { name: "Models" })).toHaveAttribute("aria-pressed", "true")
  })

  it("falls back to Users on the withdrawn /admin/networks resource", async () => {
    renderAt("/admin/networks", routeUsers)
    expect(await screen.findByRole("button", { name: "Users" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
    expect(screen.queryByRole("button", { name: "Networks" })).not.toBeInTheDocument()
  })

  it("navigates to /admin/runs and renders the Runs tab when Runs is clicked", async () => {
    const http = renderAt("/admin/users", routeUsers)
    http.route("/api/v1/admin/runs", { data: [], meta: LIST_META })
    http.route("/api/v1/admin/backends", [])
    await screen.findByRole("button", { name: "Users" })
    await userEvent.click(screen.getByRole("button", { name: "Runs" }))
    expect(screen.getByRole("button", { name: "Runs" })).toHaveAttribute("aria-pressed", "true")
    expect(await screen.findByRole("table")).toBeInTheDocument()
  })
})
