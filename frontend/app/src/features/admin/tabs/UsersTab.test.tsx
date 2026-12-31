/** Status drives which lifecycle action a row offers, pending gets Approve/Reject, active gets Disable, disabled gets Enable, and each must hit its matching endpoint. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { apiRequests, renderApp, routeAuth, stubFetch, type FetchStub } from "@/test/query-harness"
import { AdminActionSlot } from "../action-slot"
import { UsersTab } from "./UsersTab"

let http: FetchStub

/** The tab as AdminPage mounts it, inside the header action slot. */
const usersTab = (
  <AdminActionSlot>
    <UsersTab />
  </AdminActionSlot>
)

beforeEach(() => {
  http = stubFetch()
})

const user = (status: "pending" | "active" | "disabled", role: "admin" | "member" = "member") => ({
  id: "u1",
  username: "maggie",
  email: "maggie@example.org",
  role,
  status,
  created_at: "2026-01-01T00:00:00Z",
  last_login: null,
  balance: -1_500_000,
  no_limit: false,
})

const setup = (
  status: "pending" | "active" | "disabled",
  role: "admin" | "member" = "member",
  billing = false,
) => {
  routeAuth(http, { version: { billing } })
  const row = user(status, role)
  for (const action of ["approve", "disable", "enable"])
    http.route(`/api/v1/admin/users/u1/${action}`, row, 200)
  http.route("/api/v1/admin/users/u1/role", row, 200)
  http.route("/api/v1/admin/users", {
    data: [row],
    meta: { count: 1, limit: 200, offset: 0, total: 1 },
  })
  renderApp(usersTab, { stub: http })
}

const openMenu = async () => {
  await screen.findByText("maggie")
  await userEvent.click(screen.getByRole("button", { name: "User actions" }))
}

const posted = (path: string) =>
  apiRequests(http).find((r) => r.method === "POST" && r.path === path)
const patched = (path: string) =>
  apiRequests(http).find((r) => r.method === "PATCH" && r.path === path)

describe("UsersTab", () => {
  it("approves a pending user", async () => {
    setup("pending")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /approve/i }))
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/approve")).toBeDefined())
  })

  it("rejects a pending user through the disable route", async () => {
    setup("pending")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /reject/i }))
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/disable")).toBeDefined())
  })

  it("offers only Disable, not Approve or Enable, for an active user, and no Wallet without billing", async () => {
    setup("active")
    await openMenu()
    const disable = await screen.findByRole("menuitem", { name: /disable/i })
    expect(screen.queryByRole("menuitem", { name: /wallet/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /enable/i })).not.toBeInTheDocument()
    await userEvent.click(disable)
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/disable")).toBeDefined())
  })

  it("offers only Enable, not Approve or Disable, for a disabled user", async () => {
    setup("disabled")
    await openMenu()
    expect(screen.getByText("Disabled")).toBeInTheDocument()
    const enable = await screen.findByRole("menuitem", { name: /enable/i })
    expect(screen.queryByRole("menuitem", { name: /approve/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("menuitem", { name: /disable/i })).not.toBeInTheDocument()
    await userEvent.click(enable)
    await waitFor(() => expect(posted("/api/v1/admin/users/u1/enable")).toBeDefined())
  })

  it("shows the role as a badge, not an inline control, and no Balance column without billing", async () => {
    setup("active", "member")
    await screen.findByText("maggie")
    expect(screen.getByText("Member")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^admin$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /^member$/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("columnheader", { name: "Balance" })).not.toBeInTheDocument()
  })

  it("promotes a member to admin from the row menu", async () => {
    setup("active", "member")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /make admin/i }))
    const request = patched("/api/v1/admin/users/u1/role")
    expect(request).toBeDefined()
    expect(request?.body).toEqual({ role: "admin" })
  })

  it("offers to demote an admin back to member from the row menu", async () => {
    setup("active", "admin")
    await openMenu()
    await userEvent.click(await screen.findByRole("menuitem", { name: /make member/i }))
    const request = patched("/api/v1/admin/users/u1/role")
    expect(request).toBeDefined()
    expect(request?.body).toEqual({ role: "member" })
  })

  it("sorts by created_at on the backend and sends the search box as filter_q", async () => {
    setup("active")
    await screen.findByText("maggie")
    const lastUrl = () =>
      new URL(
        apiRequests(http)
          .filter((r) => r.path === "/api/v1/admin/users")
          .at(-1)!.url,
      )
    expect(lastUrl().searchParams.get("sort_by")).toBe("created_at")
    expect(lastUrl().searchParams.get("sort_dir")).toBe("desc")

    await userEvent.type(screen.getByPlaceholderText("Search users…"), "mag")
    await waitFor(() => expect(lastUrl().searchParams.get("filter_q")).toContain("mag"))
  })

  it("offers to clear filters when q matches nothing", async () => {
    http.route("/api/v1/admin/users", {
      data: [],
      meta: { count: 0, limit: 25, offset: 0, total: 0 },
    })
    renderApp(usersTab, { stub: http, route: "/?q=zzz" })
    expect(await screen.findByText("No users match this filter.")).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Clear filters" })).toBeInTheDocument()
  })

  it("adds a toned Balance column and the Wallet item when billing is on", async () => {
    setup("active", "member", true)
    expect(await screen.findByRole("columnheader", { name: "Balance" })).toBeInTheDocument()
    expect(screen.getByText("-1.50 EUR")).toHaveClass("text-destructive")
    await openMenu()
    expect(await screen.findByRole("menuitem", { name: /wallet/i })).toBeInTheDocument()
  })

  it("shows No limit in place of that user's balance", async () => {
    routeAuth(http, { version: { billing: true } })
    const row = user("active")
    http.route("/api/v1/admin/users", {
      data: [row, { ...row, id: "u2", username: "bart", no_limit: true }],
      meta: { count: 2, limit: 200, offset: 0, total: 2 },
    })
    renderApp(usersTab, { stub: http })
    expect(await screen.findByText("No limit")).toHaveClass("text-muted-foreground")
    expect(screen.getAllByText("-1.50 EUR")).toHaveLength(1)
  })
})
