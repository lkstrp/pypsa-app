/** The Settings page over the query harness. */
import { render, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { AppRoutes } from "@/App"
import type { components } from "@/lib/api/schema"
import { CONNECTIONS, refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"

type SettingsOut = components["schemas"]["SettingsOut"]

const RATE = { input: 3, output: 15, cache_read: 0.3, cache_write: 3.75 }

const SETTINGS: SettingsOut = {
  k: 3,
  threshold: 0.8,
  retention_days: 30,
  idle_hours: 24,
  prices: { "sim-m": RATE, "judge-m": null },
  price_roles: { "sim-m": ["sim"], "judge-m": ["judge"] },
  last_aa: {
    batch: "aa-1",
    finished_at: "2026-02-01T10:00:00Z",
    rate_a: 0.9,
    rate_b: 0.8,
    diff: 0.1,
    interval: [-0.05, 0.25],
  },
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/settings", SETTINGS)
  http.route("/api/settings/connections", CONNECTIONS)
})

function renderPage(client = testQueryClient()) {
  const Wrapper = wrapper(client, ["/settings"])
  render(
    <Wrapper>
      <AppRoutes />
    </Wrapper>,
  )
}

const puts = () => http.requests.filter((r) => r.method === "PUT")

describe("Settings page", () => {
  it("loads the gate, prices and retention into the form", async () => {
    renderPage()
    expect(await screen.findByLabelText("k")).toHaveValue(3)
    expect(screen.getByLabelText("Threshold")).toHaveValue(0.8)
    expect(screen.getByLabelText("Retention days")).toHaveValue(30)
    expect(screen.getByLabelText("Idle hours")).toHaveValue(24)
    expect(screen.getByLabelText("sim-m input")).toHaveValue(3)
    expect(screen.getByLabelText("sim-m cache-write")).toHaveValue(3.75)
    expect(screen.getByLabelText("judge-m input")).toHaveValue(null)
    expect(screen.getByText("Sim")).toBeInTheDocument()
    expect(screen.getByText("Judge")).toBeInTheDocument()
  })

  it("saves with a PUT of the parsed body", async () => {
    const user = userEvent.setup()
    renderPage()
    const k = await screen.findByLabelText("k")
    await user.clear(k)
    await user.type(k, "5")
    await user.clear(screen.getByLabelText("Retention days"))
    await user.clear(screen.getByLabelText("Idle hours"))
    await user.type(screen.getByLabelText("Idle hours"), "48")
    await user.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0].path).toBe("/api/settings")
    expect(puts()[0].body).toEqual({
      k: 5,
      threshold: 0.8,
      retention_days: null,
      idle_hours: 48,
      prices: { "sim-m": RATE, "judge-m": null },
    })
  })

  it("names the retention default and what an empty field does", async () => {
    renderPage()
    const panel = await screen.findByRole("region", { name: "Retention" })
    expect(panel).toHaveTextContent("90 days by default")
    expect(panel).toHaveTextContent("Save an empty field to keep everything")
  })

  it("alerts on a half-filled price row and sends nothing", async () => {
    const user = userEvent.setup()
    renderPage()
    await user.type(await screen.findByLabelText("judge-m input"), "2")
    await user.click(screen.getByRole("button", { name: "Save settings" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Fill in every price of a row")
    expect(puts()).toHaveLength(0)
  })

  it("refuses to save without idle hours and sends nothing", async () => {
    const user = userEvent.setup()
    renderPage()
    const idle = await screen.findByLabelText("Idle hours")
    await user.clear(idle)
    await user.click(screen.getByRole("button", { name: "Save settings" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("Idle hours must be a whole number of at least 1")
    expect(idle).toHaveAttribute("aria-invalid", "true")
    expect(puts()).toHaveLength(0)
  })

  it("shows the last A/A beside the gate, linked to its batch", async () => {
    renderPage()
    const box = await screen.findByRole("region", { name: "Last A/A" })
    expect(within(box).getByText("90%")).toBeInTheDocument()
    expect(within(box).getByText("80%")).toBeInTheDocument()
    expect(within(box).getByText("+10 pts")).toBeInTheDocument()
    expect(within(box).getByText("-5 to +25 pts")).toBeInTheDocument()
    expect(within(box).getByRole("link", { name: "aa-1" })).toHaveAttribute("href", "/evals/batches/aa-1")
  })

  it("says so when there is no A/A batch yet", async () => {
    http.route("/api/settings", { ...SETTINGS, last_aa: null })
    renderPage()
    const box = await screen.findByRole("region", { name: "Last A/A" })
    expect(within(box).getByText("No A/A batch yet")).toBeInTheDocument()
    expect(within(box).queryByRole("link")).not.toBeInTheDocument()
  })

  it("shows the connections: version, admin, telemetry levels, key flags and untrusted senders", async () => {
    renderPage()
    const card = await screen.findByRole("region", { name: "Connections" })
    expect(await within(card).findByText("1.4.2+gabc")).toBeInTheDocument()
    expect(within(card).getByText("http://localhost:8000")).toBeInTheDocument()
    const value = (label: string) => within(card).getByText(label).nextElementSibling!
    expect(value("Admin")).toHaveTextContent("yes")
    expect(within(card).getByText("pypsa-app").parentElement).toHaveTextContent("content")
    expect(within(card).getByText("staging").parentElement).toHaveTextContent("metadata")
    expect(value("Sim key")).toHaveTextContent(/^set/)
    expect(value("Judge key")).toHaveTextContent(/^set/)
    expect(value("Judge key")).toHaveTextContent("shared with sim")
    expect(value("Receiver token")).toHaveTextContent("not set")
    expect(value("Untrusted senders this week")).toHaveTextContent("4")
    expect(within(card).queryByText("App error")).not.toBeInTheDocument()
  })

  it("shows the app's error when the app cannot be reached", async () => {
    http.route("/api/settings/connections", {
      ...CONNECTIONS,
      app_version: null,
      admin: null,
      app_error: "500: version failed",
    })
    renderPage()
    const card = await screen.findByRole("region", { name: "Connections" })
    expect(await within(card).findByText("500: version failed")).toBeInTheDocument()
    expect(within(card).getByText("Admin").nextElementSibling).toHaveTextContent("–")
  })

  it("keeps the error of a failing connections query inside its card, with the form usable", async () => {
    const user = userEvent.setup()
    http.route("/api/settings/connections", { detail: "connections down" }, 500)
    renderPage()
    const card = await screen.findByRole("region", { name: "Connections" })
    expect(await within(card).findByRole("alert")).toHaveTextContent("connections down")
    expect(screen.getAllByRole("alert")).toHaveLength(1)
    const k = screen.getByLabelText("k")
    await user.clear(k)
    await user.type(k, "4")
    await user.click(screen.getByRole("button", { name: "Save settings" }))
    await waitFor(() => expect(puts()).toHaveLength(1))
    expect(puts()[0].body).toMatchObject({ k: 4 })
  })

  it("shows the error state when the settings fail to load", async () => {
    http.route("/api/settings", { detail: "settings down" }, 500)
    renderPage()
    expect(await screen.findByText("settings down")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Save settings" })).not.toBeInTheDocument()
  })

  it("keeps the form and its unsaved edits when a refetch fails", async () => {
    const user = userEvent.setup()
    const client = testQueryClient()
    renderPage(client)
    const k = await screen.findByLabelText("k")
    await user.clear(k)
    await user.type(k, "9")
    http.route("/api/settings", { detail: "settings down" }, 500)
    await refetchAll(client)
    expect(screen.queryByText("settings down")).not.toBeInTheDocument()
    expect(screen.getByLabelText("k")).toHaveValue(9)
  })
})
