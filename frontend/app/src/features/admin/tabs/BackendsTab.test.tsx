/** The admin backends list: name/active/created/access columns, skeleton rows while pending, the row menu and the empty copy. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { BackendResponse } from "@/lib/api/types"
import { renderApp, routeAuth, stubFetch, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/lib/stores/dialogs"
import { BackendsTab } from "./BackendsTab"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  useDialogStore.getState().close()
})

const backend = (id: string, allowlist: string[] = [], isActive = true): BackendResponse => ({
  id,
  name: `backend-${id}`,
  is_active: isActive,
  restricted: allowlist.length > 0,
  signup_closed: false,
  open_to_members: allowlist.length === 0,
  priced: true,
  allowlist_users: allowlist.map((id) => ({ id, username: id, email: null })),
  created_at: "2026-01-01T00:00:00Z",
})

describe("BackendsTab", () => {
  it("lists name, active state and access: All members for an open backend, N users for a restricted one", async () => {
    http.route("/api/v1/admin/backends", [backend("b1", []), backend("b2", ["u1", "u2"], false)])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("backend-b1")).toBeInTheDocument()
    expect(screen.getByText("backend-b2")).toBeInTheDocument()
    expect(screen.getAllByText("Active")).toHaveLength(2) // header and the one active badge
    expect(screen.getByText("Inactive")).toBeInTheDocument()
    expect(screen.getByText("All members")).toBeInTheDocument()
    expect(screen.getByText("2 users")).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Created" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "Name" })).toBeInTheDocument()
  })

  it("counts a single allowlisted user in the singular", async () => {
    http.route("/api/v1/admin/backends", [backend("b1", ["u1"])])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("1 user")).toBeInTheDocument()
  })

  it("reads All members for an open backend that keeps a list", async () => {
    http.route("/api/v1/admin/backends", [
      { ...backend("b1", ["u1"]), restricted: false, open_to_members: true },
    ])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("All members")).toBeInTheDocument()
    expect(screen.queryByText("1 user")).not.toBeInTheDocument()
  })

  it("reads Admins only for a restricted backend that lists nobody", async () => {
    http.route("/api/v1/admin/backends", [
      { ...backend("b1"), restricted: true, open_to_members: false },
    ])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("Admins only")).toBeInTheDocument()
    expect(screen.queryByText("All members")).not.toBeInTheDocument()
  })

  it("renders skeleton rows while the list is pending", () => {
    http.route("/api/v1/admin/backends", () => new Promise<never>(() => {}))
    const { container } = renderApp(<BackendsTab />, { stub: http })
    expect(container.querySelectorAll("tbody tr").length).toBeGreaterThan(0)
    expect(screen.queryByText(/No backends configured/)).not.toBeInTheDocument()
  })

  it("raises the allowlist dialog from the row menu", async () => {
    http.route("/api/v1/admin/backends", [backend("b1")])
    renderApp(<BackendsTab />, { stub: http })
    await screen.findByText("backend-b1")
    await userEvent.click(screen.getByRole("button", { name: "Backend actions" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: /edit access/i }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "backend-allowlist",
      id: "b1",
      label: "backend-b1",
    })
  })

  const priceList = [
    { ...backend("b1"), priced: false },
    { ...backend("b2", [], false), priced: false },
    { ...backend("b3"), priced: true },
    { ...backend("b4"), priced: null },
  ]

  it("marks the unpriced backends, inactive ones too, while budgets are on", async () => {
    routeAuth(http, { version: { billing: true } })
    http.route("/api/v1/admin/backends", priceList)
    renderApp(<BackendsTab />, { stub: http })
    await waitFor(() => expect(screen.getAllByText("No price")).toHaveLength(2))
    const marked = screen.getAllByText("No price").map((el) => el.closest("tr")?.textContent)
    expect(marked[0]).toContain("backend-b1")
    expect(marked[1]).toContain("backend-b2")
  })

  it("shows no mark with budgets off", async () => {
    routeAuth(http, { version: { billing: false } })
    http.route("/api/v1/admin/backends", priceList)
    renderApp(<BackendsTab />, { stub: http })
    await screen.findByText("backend-b1")
    expect(screen.queryByText("No price")).not.toBeInTheDocument()
  })

  it("shows the empty copy when no backend is configured", async () => {
    http.route("/api/v1/admin/backends", [])
    renderApp(<BackendsTab />, { stub: http })
    expect(await screen.findByText("No backends configured")).toBeInTheDocument()
    expect(screen.getByText("Add one in the server configuration.")).toBeInTheDocument()
  })
})
