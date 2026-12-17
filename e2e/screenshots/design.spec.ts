/**
 * Captures the design reference screenshots (DESIGN.md section 10) on the e2e test stack.
 *
 * Run it with `make screenshots`, which brings the stack up and writes
 * `<stem>-<width>-<scheme>.png` into `frontend/screenshots/`. It needs no credentials: the
 * `setup` project signs in the stack's test admin, and the spec seeds a fresh project with
 * the fixture network, the fixture workflow and one settled run, a map and a report. The
 * stack has no LLM key, so the assistant reply that opens them on the stage is stubbed at
 * the network layer, as journey 6 does. Not part of `make test-e2e` or CI.
 */
import fs from "node:fs"
import path from "node:path"
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import {
  cloneFixtureWorkflow,
  importFixtureNetwork,
  submitFixtureRun,
  waitForRunSettled,
} from "../helpers/api"

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
]
const SCHEMES = ["light", "dark"] as const

const CHANGE_LINE = "Opened the report, run, map and network"

const RUN_TIMEOUT_MS = 10 * 60_000

// The workflow clone, the run on a cold stack and the capture passes.
test.setTimeout(RUN_TIMEOUT_MS + 10 * 60_000)

/**
 * Waits out the loaders a resize or a scheme switch can set off after the network went quiet.
 * The pause covers the delay before `Spinner` shows itself.
 */
async function settle(page: Page) {
  await page.waitForLoadState("networkidle")
  await page.waitForTimeout(300)
  await expect(page.locator(":is(.animate-spin, .animate-pulse):visible")).toHaveCount(0, {
    timeout: 30_000,
  })
}

/** Captures `stem` at every viewport and colour scheme, running `prepare` before each shot. */
async function captureAll(page: Page, stem: string, prepare?: () => Promise<void>) {
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    for (const colorScheme of SCHEMES) {
      await page.emulateMedia({ colorScheme })
      if (prepare) await prepare()
      await settle(page)
      // Finishes the colour transitions a scheme switch starts, which would otherwise show half-faded.
      await page.screenshot({
        path: path.join(OUTPUT_DIR, `${stem}-${viewport.width}-${colorScheme}.png`),
        animations: "disabled",
      })
    }
  }
}

test("capture design reference screenshots", async ({ page, request }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `Design screenshots ${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const network = await importFixtureNetwork(request, projectId, `design-network-${suffix}`)
  await cloneFixtureWorkflow(request, projectId)
  const runId = await submitFixtureRun(request, projectId)
  expect(await waitForRunSettled(request, runId, RUN_TIMEOUT_MS)).toBe("COMPLETED")

  const map = await request.post("/api/v1/maps/", {
    data: { project_id: projectId, name: `Design map ${suffix}` },
  })
  expect(map.status(), await map.text()).toBeLessThan(300)
  const { id: mapId } = (await map.json()) as { id: string }

  // `installed_capacity` needs no optimization results, so the fixture's unsolved network draws.
  const directive =
    `::chart{source="statistics" form="bar" networks='${JSON.stringify([network.path])}' ` +
    `query='${JSON.stringify({ metric: "installed_capacity" })}'}`
  const report = await request.post("/api/v1/reports/", {
    data: {
      name: `Design report ${suffix}`,
      project_id: projectId,
      markdown: `Installed capacity of the fixture network.\n\n${directive}`,
    },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  const sessionId = randomUUID()
  const now = new Date().toISOString()
  const session = {
    id: sessionId,
    name: "Design screenshots",
    model: null,
    project_id: projectId,
    created_at: now,
    updated_at: now,
  }
  const user = {
    id: randomUUID(),
    role: "user",
    parts: {
      version: 1,
      parts: [{ type: "text", text: "Open the report, the run, the map and the network" }],
    },
    parts_seq: "0",
    active: true,
    status: "complete",
    created_at: now,
    input_tokens: null,
    output_tokens: null,
    cache_read_tokens: null,
    cache_write_tokens: null,
  }
  const pane = (tabs: { kind: string; id: string }[]) => ({ type: "pane", active: 0, tabs })
  const reply = {
    ...user,
    id: randomUUID(),
    role: "assistant",
    parts: {
      version: 1,
      parts: [
        {
          type: "text",
          text: "I put the report beside the run, with the map above the network on the right.",
        },
        {
          type: "layout",
          layout: {
            type: "split",
            dir: "h",
            children: [
              {
                size: 1,
                node: pane([
                  { kind: "report", id: reportId },
                  { kind: "run", id: runId },
                ]),
              },
              {
                size: 1,
                node: {
                  type: "split",
                  dir: "v",
                  children: [
                    { size: 1, node: pane([{ kind: "map", id: mapId }]) },
                    { size: 1, node: pane([{ kind: "network", id: network.path }]) },
                  ],
                },
              },
            ],
          },
          adds: null,
          lines: [CHANGE_LINE],
        },
      ],
    },
  }
  const frame = (name: string, id: string, data: object) =>
    `id: ${id}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`

  // The panel only asks for sessions once the version endpoint says the agent is ready.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, agent: "ready" } })
  })
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) =>
    route.fulfill({ json: [session] }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}$`), (route) =>
    route.fulfill({ json: { ...session, messages: [user], monitors: [], seq: "1-0" } }),
  )
  // Held until Home is captured, since the reply's layout replaces the empty stage. A long
  // retry keeps the browser from reconnecting when the finite body ends.
  let release!: () => void
  const homeCaptured = new Promise<void>((resolve) => (release = resolve))
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}/stream`), async (route) => {
    await homeCaptured
    await route.fulfill({
      status: 200,
      headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
      body: `retry: 600000\n\n${frame("message", "2-0", { event: "message", message: reply })}`,
    })
  })

  const rail = page.getByRole("navigation", { name: "Rail" })

  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.waitForLoadState("networkidle")
  await captureAll(page, "home")
  release()

  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await expect(page.locator("[data-pane]")).toHaveCount(3)
  await expect(page.locator('[data-map-idle="true"]')).toBeVisible({ timeout: 60_000 })
  await page.waitForLoadState("networkidle")
  await captureAll(page, "stage")

  for (const name of ["Library", "Activity"]) {
    await captureAll(page, `flyout-${name.toLowerCase()}`, async () => {
      // Reopened for each shot, since a resize or a scheme change may close it.
      await page.keyboard.press("Escape")
      await rail.getByRole("button", { name }).click()
      await page.getByRole("complementary", { name: `${name} flyout` }).waitFor()
    })
    await page.keyboard.press("Escape")
  }

  await captureAll(page, "on-stage", async () => {
    await page.keyboard.press("Escape")
    await page.getByRole("button", { name: "On stage" }).click()
    await page.getByRole("group", { name: "Pane 1" }).waitFor()
  })
  await page.keyboard.press("Escape")

  await page.locator(`[data-pill="run:${runId}"]`).click()
  // The Overview loads behind a spinner that networkidle alone does not wait out.
  await expect(page.getByText("Duration", { exact: true }).first()).toBeVisible()
  await captureAll(page, "run")
  await page.locator(`[data-pill^="report:"]`).click()

  await page.goto("/projects")
  await page.waitForLoadState("networkidle")
  await captureAll(page, "projects")

  await captureAll(page, "settings", async () => {
    await page.keyboard.press("Escape")
    await rail.getByRole("button", { name: "Settings" }).click()
    await page.getByRole("dialog", { name: "Settings" }).waitFor()
  })
  await page.keyboard.press("Escape")

  await page.goto("/admin/users")
  await page.waitForLoadState("networkidle")
  const resources = (
    await page.getByRole("group", { name: "Resources" }).getByRole("button").allInnerTexts()
  ).map((label) => label.trim().toLowerCase())
  expect(resources.length).toBeGreaterThan(0)
  for (const resource of resources) {
    await page.goto(`/admin/${resource}`)
    await page.waitForLoadState("networkidle")
    await captureAll(page, `admin-${resource}`)
  }
})
