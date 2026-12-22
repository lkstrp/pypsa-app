/**
 * Captures the design reference screenshots (DESIGN.md section 10) on the e2e test stack.
 *
 * Run it with `make screenshots`, which brings the stack up and writes
 * `<stem>-<width>-<scheme>.png` into `frontend/screenshots/`. It needs no credentials: the
 * `setup` project signs in the stack's test admin, and the spec seeds a project with
 * the fixture network, the fixture workflow and one settled run, a map and a report. The
 * stack has no LLM key, so the assistant reply that opens them on the stage is stubbed at
 * the network layer, as journey 6 does. Not part of `make test-e2e` or CI.
 */
import fs from "node:fs"
import path from "node:path"
import { randomUUID } from "node:crypto"
import { expect, test, type Page, type Route } from "@playwright/test"

import {
  cloneFixtureWorkflow,
  E2E_USER,
  ensureUser,
  importFixtureNetwork,
  submitFixtureRun,
  waitForRunSettled,
} from "../helpers/api"
import { stubAssistantReply } from "../helpers/assistant"

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
]
const SCHEMES = ["light", "dark"] as const

const REGIONS = path.join(__dirname, "..", "fixtures", "regions.geojson")
const REGIONS_PATH = "inputs/regions.geojson"

/** One callout of each kind and a table with a text column and two numeric ones. */
const REPORT_BODY = [
  "> [!NOTE]",
  "> The fixture network is a small example system.",
  "",
  "> [!TIP]",
  "> Compare scenarios from the command bar.",
  "",
  "> [!IMPORTANT]",
  "> Capacities are nominal, before any expansion.",
  "",
  "> [!WARNING]",
  "> Results are from an unsolved network.",
  "",
  "> [!CAUTION]",
  "> Cost assumptions are placeholders.",
  "",
  "| Carrier | Capacity | Change |",
  "| --- | ---: | ---: |",
  "| Wind | 12 GW | -3 % |",
  "| Solar | 8 GW | 15 % |",
  "| Gas | 5 GW | -40 % |",
].join("\n")

const CHANGE_LINE = "Opened the report, run, map and network"

const RUN_TIMEOUT_MS = 10 * 60_000

// The workflow clone, the run on a cold stack and the capture passes.
test.setTimeout(RUN_TIMEOUT_MS + 10 * 60_000)

/**
 * Waits out the loaders a resize or a scheme switch can set off after the network went quiet.
 * The pause covers the delay before `Spinner` shows itself.
 */
async function settle(page: Page, { loading = false }: { loading?: boolean } = {}) {
  // Leftover hover and focus would show in the shot.
  await page.mouse.move(1, 1)
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.waitForTimeout(300)
  // A held request is the state being shot, so neither the network nor its spinner is waited out.
  if (loading) return
  await page.waitForLoadState("networkidle")
  await expect(page.locator(":is(.animate-spin, .animate-pulse):visible")).toHaveCount(0, {
    timeout: 30_000,
  })
}

/** Holds the requests matching `url` until `release` runs, so the page stays in its loading state. */
async function holdRequests(page: Page, url: RegExp) {
  let release!: () => void
  const gate = new Promise<void>((resolve) => (release = resolve))
  const held: Route[] = []
  const handler = async (route: Route) => {
    held.push(route)
    await gate
    await route.continue().catch(() => {})
  }
  await page.route(url, handler)
  return async () => {
    release()
    await page.unroute(url, handler)
  }
}

/** Answers `url` with the real response, its lists emptied. */
async function stubEmptyList(page: Page, url: RegExp) {
  await page.route(url, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    for (const [key, value] of Object.entries(body)) {
      if (Array.isArray(value)) body[key] = []
      else if (key === "meta" && value && typeof value === "object") {
        body[key] = { ...value, total: 0, count: 0 }
      } else if (typeof value === "number" && /total|count/.test(key)) body[key] = 0
    }
    await route.fulfill({ response, json: body })
  })
}

const MICROS = 1_000_000
const METER_DAYS = [
  { day: 1, llm: 1.2, compute: 0.6, exec: 0.1 },
  { day: 2, llm: 0.8, compute: 1.4, exec: 0.2 },
  { day: 4, llm: 2.1, compute: 0.9, exec: 0.3 },
  { day: 5, llm: 0.5, compute: 2.2, exec: 0.1 },
  { day: 8, llm: 1.7, compute: 0.4, exec: 0.4 },
  { day: 9, llm: 0.9, compute: 1.1, exec: 0.2 },
]
const METER_UNITS = {
  llm: "tokens",
  compute: "core-hours",
  exec: "calls",
} as const
const METERS = ["llm", "compute", "exec"] as const

/** A priced month of usage across meters, in micro-units, for the current UTC month. */
function pricedUsage() {
  const month = new Date().toISOString().slice(0, 7)
  const daily = METER_DAYS.flatMap((d) =>
    METERS.map((meter) => ({
      day: `${month}-${String(d.day).padStart(2, "0")}`,
      meter,
      amount: Math.round(d[meter] * MICROS),
      quantity: Math.round(d[meter] * 1000),
    })),
  )
  const amountOf = (meter: (typeof METERS)[number]) =>
    daily.filter((d) => d.meter === meter).reduce((sum, d) => sum + d.amount, 0)
  const total = METERS.reduce((sum, meter) => sum + amountOf(meter), 0)
  return { month, daily, amountOf, total }
}

/** Answers the signed-in user's usage and wallet with a priced month and a balance line. */
async function stubMeUsage(page: Page) {
  const { month, daily, amountOf, total } = pricedUsage()
  await page.route(/\/api\/v1\/me\/usage(\?.*)?$/, (route) =>
    route.fulfill({
      json: {
        currency: "EUR",
        daily,
        first_month: month,
        month,
        priced: true,
        total,
        meters: METERS.map((meter) => ({
          meter,
          amount: amountOf(meter),
          quantity: Math.round(amountOf(meter) / 1000),
          unit: METER_UNITS[meter],
          resources: [],
        })),
        projects: [
          {
            project_id: null,
            project_name: "Design screenshots",
            amount: total,
            runs: 6,
            sessions: 4,
          },
        ],
      },
    }),
  )
  await page.route(/\/api\/v1\/me\/wallet(\?.*)?$/, (route) =>
    route.fulfill({
      json: {
        currency: "EUR",
        gating: true,
        balance: 42 * MICROS,
        hard_limit: false,
        monthly_credit: 50 * MICROS,
        next_top_up: null,
      },
    }),
  )
}

/** Answers the admin usage with a priced month and a few users. */
async function stubAdminUsage(page: Page) {
  const { month, daily, total } = pricedUsage()
  const names = ["admin", "ada", "grace"]
  await page.route(/\/api\/v1\/admin\/usage(\?.*)?$/, (route) =>
    route.fulfill({
      json: {
        currency: "EUR",
        daily,
        first_month: month,
        month,
        priced: true,
        total,
        outstanding_credit: 120 * MICROS,
        users: names.map((username, i) => ({
          user_id: `00000000-0000-4000-8000-00000000000${i + 1}`,
          username,
          balance: (40 - i * 15) * MICROS,
          hard_limit: i === 2,
          monthly_credit: 50 * MICROS,
          total: Math.round((total * (3 - i)) / 6),
          by_meter: {
            llm: Math.round((total * (3 - i)) / 12),
            compute: Math.round((total * (3 - i)) / 18),
            exec: Math.round((total * (3 - i)) / 36),
          },
        })),
      },
    }),
  )
}

const VERSION_URL = /\/api\/v1\/version\/?$/

/** Answers /version with the real response, its `auth` block patched. */
async function stubAuthConfig(page: Page, patch: Record<string, unknown>) {
  await page.route(VERSION_URL, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as { auth?: Record<string, unknown> }
    body.auth = { ...body.auth, ...patch }
    await route.fulfill({ response, json: body })
  })
}

const SIGNUP_PASSWORD = "design-pass-123"

/** Captures `stem` at every viewport and colour scheme, running `prepare` before each shot. */
async function captureAll(
  page: Page,
  stem: string,
  prepare?: () => Promise<void>,
  options: { loading?: boolean; viewports?: typeof VIEWPORTS } = {},
) {
  const { viewports = VIEWPORTS, ...settleOptions } = options
  for (const viewport of viewports) {
    await page.setViewportSize(viewport)
    for (const colorScheme of SCHEMES) {
      await page.emulateMedia({ colorScheme })
      if (prepare) await prepare()
      await settle(page, settleOptions)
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

  // A geometry choropleth, so the map tab shows a legend card.
  const upload = await request.post(`/api/v1/projects/${projectId}/workdir/files`, {
    multipart: {
      path: REGIONS_PATH,
      file: {
        name: "regions.geojson",
        mimeType: "application/geo+json",
        buffer: fs.readFileSync(REGIONS),
      },
    },
  })
  expect(upload.status(), await upload.text()).toBe(201)
  const map = await request.post("/api/v1/maps/", {
    data: {
      project_id: projectId,
      name: `Design map ${suffix}`,
      spec: {
        version: 1,
        layers: [
          {
            id: "regions",
            type: "geometry",
            name: "Regional demand",
            source: { kind: "file", path: REGIONS_PATH },
            params: { form: "choropleth", query: { value: "demand", unit: "MW" } },
          },
        ],
      },
    },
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
      markdown: `Installed capacity of the fixture network.\n\n${REPORT_BODY}\n\n${directive}`,
    },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  // Four more reports with long names, so the tab strip overflows.
  const extraNames = [
    "Hydrogen iron making siting, draft",
    "DE-GB interconnector: cost-benefit",
    "Offshore wind curtailment by bus, 2030",
    "Storage dispatch under the CO2 cap",
  ].map((name) => `${name} ${suffix}`)
  for (const name of extraNames) {
    const extra = await request.post("/api/v1/reports/", {
      data: { name, project_id: projectId, markdown: "Placeholder." },
    })
    expect(extra.status(), await extra.text()).toBe(201)
  }

  // Held until Home is captured, since the reply's layout replaces the empty stage.
  // The agent opens one group on an empty stage, so every surface is a tab of it.
  const release = await stubAssistantReply(page, {
    projectId,
    name: "Design screenshots",
    prompt: "Open the report, the run, the map and the network",
    parts: [
      {
        type: "text",
        text: "I opened the report, the run, the map and the network.",
      },
      {
        type: "layout",
        layout: {
          type: "pane",
          active: 0,
          tabs: [
            { kind: "report", id: reportId },
            { kind: "run", id: runId },
            { kind: "map", id: mapId },
            { kind: "network", id: network.path },
          ],
        },
        adds: [
          { kind: "report", id: reportId },
          { kind: "run", id: runId },
          { kind: "map", id: mapId },
          { kind: "network", id: network.path },
        ].map((surface) => ({ surface, slot: "main", anchor: null })),
        lines: [CHANGE_LINE],
      },
    ],
  })

  const accountButton = page.getByRole("button", { name: "Account" })

  // New project is a blank chat that creates nothing until the first send.
  await page.goto("/projects/new")
  await expect(page.getByRole("heading", { name: "What do you want to model?" })).toBeVisible()
  await page.waitForLoadState("networkidle")
  await expect(page.getByTestId("assistant-header")).toHaveCount(0)
  await captureAll(page, "new-project")

  // An empty project has nothing to stage, so the chat fills the page.
  const emptyProject = await request.post("/api/v1/projects/", {
    data: { name: `Design chat only ${suffix}` },
  })
  expect(emptyProject.status(), await emptyProject.text()).toBe(201)
  const { id: emptyProjectId } = (await emptyProject.json()) as { id: string }
  await page.goto(`/projects/${emptyProjectId}`)
  await expect(page.getByPlaceholder("Describe a question or a scenario…")).toBeVisible()
  await expect(page.locator("[data-empty-stage]")).toHaveCount(0)
  await page.waitForLoadState("networkidle")
  await expect(
    page.getByTestId("assistant-header").getByRole("button", { name: "History" }),
  ).toBeVisible()
  await expect(
    page.getByTestId("assistant-header").getByRole("button", { name: "New conversation" }),
  ).toHaveCount(0)
  await captureAll(page, "chat-only")

  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.waitForLoadState("networkidle")
  await captureAll(page, "home")
  release()

  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await page.locator('[data-pill^="map:"]').click()
  await expect(page.locator('[data-map-idle="true"]')).toBeVisible({
    timeout: 60_000,
  })
  await page.waitForLoadState("networkidle")
  await captureAll(page, "layout")

  // Selecting the choropleth layer row in the Layers drawer shows its legend card expanded.
  const layersToggle = page.getByRole("button", { name: "Layers", exact: true })
  await layersToggle.click()
  await page.getByRole("region", { name: "Layers" }).locator("li [role=button]").first().click()
  await expect(page.getByRole("region", { name: "Legend card" })).toBeVisible()
  await expect(page.getByRole("button", { name: "Collapse legend" })).toBeVisible()
  await captureAll(page, "map-legend")
  await layersToggle.click()

  await page.locator('[data-pill^="report:"]').click()
  await expect(page.getByRole("table").first()).toBeVisible()
  await captureAll(page, "report-content", async () => {
    await page.getByRole("table").first().scrollIntoViewIfNeeded()
  })

  await page.locator('[data-pill^="network:"]').click()
  await page.getByRole("tab", { name: "Tables", exact: true }).click()
  await expect(page.getByRole("table").first()).toBeVisible()
  await captureAll(page, "network-table")
  await page.locator('[data-pill^="map:"]').click()

  await page.keyboard.press("ControlOrMeta+J")
  await expect(page.getByRole("separator", { name: "Show chat" })).toBeVisible()
  await captureAll(page, "chat-hidden")
  await page.keyboard.press("ControlOrMeta+J")
  await expect(page.getByRole("separator", { name: "Resize chat" })).toBeVisible()

  await page.locator(`[data-pill="run:${runId}"]`).click()
  // The Overview loads behind a spinner that networkidle alone does not wait out.
  await expect(page.getByText("Duration", { exact: true }).first()).toBeVisible()
  await captureAll(page, "run")

  // The Runs panel opens as a tab of the group and is closed again after the shot.
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands").fill("Open Runs")
  await page.keyboard.press("Enter")
  await expect(page.locator('[data-pill^="activity:"]')).toBeVisible()
  await expect(page.getByRole("group", { name: "Filter by status" })).toBeVisible()
  await captureAll(page, "run-list")
  await page.locator('[data-pill^="activity:"]').click({ button: "right" })
  await page.getByRole("menuitem", { name: "Close", exact: true }).click()
  await expect(page.locator('[data-pill^="activity:"]')).toHaveCount(0)
  await page.locator(`[data-pill^="report:"]`).click()

  // The report's inspector column, light and dark at 1280. Closed again so later captures stay as they were.
  await page.setViewportSize(VIEWPORTS[0])
  await page.getByRole("button", { name: "Inspector" }).click()
  for (const label of ["Outline", "Properties", "Linked"]) {
    await expect(page.getByText(label, { exact: true }).first()).toBeVisible()
  }
  await captureAll(page, "report-inspector", undefined, { viewports: [VIEWPORTS[0]] })
  await page.getByRole("button", { name: "Inspector" }).click()
  await expect(page.getByText("Properties", { exact: true })).toHaveCount(0)
  const stageUrl = page.url()

  // Three groups, from a link, at a width that holds them. A third group needs 1440 px.
  const hash = new URL(stageUrl).hash
  const tokenOf = (id: string) => hash.match(new RegExp(`([a-z]+)\\.${id}`))?.[1]
  const [reportTok, runTok, mapTok] = [reportId, runId, mapId].map(tokenOf)
  expect(reportTok && runTok && mapTok).toBeTruthy()
  const threeUrl = new URL(stageUrl)
  threeUrl.hash = `#v2/${reportTok}.${reportId},${runTok}.${runId},${mapTok}.${mapId}`
  await page.setViewportSize({ width: 1920, height: 1080 })
  await page.goto("about:blank")
  await page.goto(threeUrl.toString())
  await expect(page.locator("[data-group-id]")).toHaveCount(3)
  await expect(page.locator('[data-map-idle="true"]')).toBeVisible({ timeout: 60_000 })
  await page.waitForLoadState("networkidle")
  await captureAll(page, "groups-three", undefined, { viewports: [VIEWPORTS[1]] })

  // A Compare tab of the report and another open surface.
  await page.setViewportSize(VIEWPORTS[0])
  await page.goto("about:blank")
  await page.goto(stageUrl)
  await expect(page.locator('[data-pill^="report:"]')).toBeVisible()
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page
    .locator('[data-slot="command-group"]', { hasText: "Compare with…" })
    .getByRole("option")
    .first()
    .click()
  await expect(page.locator('[data-pill^="compare:"]')).toBeVisible()
  await page.waitForLoadState("networkidle")
  await captureAll(page, "compare", undefined, { viewports: [VIEWPORTS[0]] })
  await page.locator('[data-pill^="compare:"]').click({ button: "right" })
  await page.getByRole("menuitem", { name: "Close", exact: true }).click()
  await expect(page.locator('[data-pill^="compare:"]')).toHaveCount(0)
  await page.locator('[data-pill^="report:"]').click()

  // Overlays over the stage.
  await captureAll(page, "switcher", async () => {
    await page.keyboard.press("Escape")
    await page.getByRole("button", { name: "Switch project" }).click()
    await page.getByRole("searchbox", { name: "Search projects" }).waitFor()
  })
  await page.keyboard.press("Escape")

  const commandBar = page.getByRole("button", {
    name: "Type a command or search…",
  })
  const openCommand = (query?: string) => async () => {
    await page.keyboard.press("Escape")
    await commandBar.click()
    const input = page.getByPlaceholder("Search commands")
    await input.waitFor()
    if (query) await input.fill(query)
  }
  await captureAll(page, "command", openCommand())
  await page.keyboard.press("Escape")
  await captureAll(page, "command-results", openCommand("cap"))
  await page.keyboard.press("Escape")
  await captureAll(page, "command-empty", openCommand("zzzz"))
  await page.keyboard.press("Escape")

  await captureAll(page, "account", async () => {
    await page.keyboard.press("Escape")
    await accountButton.click()
    await page.getByRole("menu").waitFor()
  })
  await page.keyboard.press("Escape")

  await stubMeUsage(page)
  const settingsDialog = page.getByRole("dialog", { name: "Settings" })
  const openSettings = async (label?: string) => {
    await page.keyboard.press("Escape")
    await accountButton.click()
    await page.getByRole("menuitem", { name: "Settings" }).click()
    await settingsDialog.waitFor()
    if (label) await settingsDialog.getByRole("tab", { name: label, exact: true }).click()
  }
  await openSettings()
  const sectionLabels = (
    await settingsDialog
      .getByRole("tablist", { name: "Settings sections" })
      .getByRole("tab")
      .allInnerTexts()
  ).map((label) => label.trim())
  expect(sectionLabels.length).toBeGreaterThan(0)
  await page.keyboard.press("Escape")
  for (const label of sectionLabels) {
    // Named after the board ids, where "Assistant model" is `model`.
    const section = label === "Assistant model" ? "model" : label.toLowerCase()
    await captureAll(page, `settings-${section}`, () => openSettings(label))
    await page.keyboard.press("Escape")
  }

  await captureAll(page, "shortcuts-dialog", async () => {
    await page.keyboard.press("Escape")
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
    await page.keyboard.press("ControlOrMeta+/")
    await page.getByRole("dialog", { name: "Keyboard shortcuts" }).waitFor()
  })
  await page.keyboard.press("Escape")

  while ((await page.locator("[data-group-id]").count()) > 1) {
    await page.locator("[data-group-id]").last().getByRole("button", { name: "More" }).click()
    await page.getByRole("menuitem", { name: "Close", exact: true }).click()
  }
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await page.waitForLoadState("networkidle")

  // Verb menus over the workspace, the chat's session menu, a tab pill's context menu and the group's More.
  await captureAll(page, "session-menu", async () => {
    await page.keyboard.press("Escape")
    await page
      .getByTestId("assistant-header")
      .locator("button:has(svg.lucide-chevron-down)")
      .click()
    await page.getByRole("menu").waitFor()
  })
  await page.keyboard.press("Escape")
  await captureAll(page, "tab-menu", async () => {
    await page.keyboard.press("Escape")
    await page.locator("[data-pill]").first().click({ button: "right" })
    await page.getByRole("menu").waitFor()
  })
  await page.keyboard.press("Escape")
  await captureAll(page, "group-more", async () => {
    await page.keyboard.press("Escape")
    await page
      .locator("[data-group-id]")
      .first()
      .getByRole("button", { name: "More", exact: true })
      .click()
    await page.getByRole("menu").waitFor()
  })
  await page.keyboard.press("Escape")

  await captureAll(page, "single")

  for (const name of extraNames) {
    await page.getByRole("button", { name: "Add a tab to this group" }).click()
    await page.getByPlaceholder("Search commands").fill(name)
    await page.keyboard.press("Enter")
    await expect(page.getByPlaceholder("Search commands")).toBeHidden()
  }
  await page.waitForLoadState("networkidle")
  await captureAll(page, "tabs", async () => {
    await page.keyboard.press("Escape")
    await page.locator("[data-more]").click()
    await page.locator('[data-slot="popover-content"]').waitFor()
  })
  await page.keyboard.press("Escape")

  // A run that no longer exists, opened through a layout link, beside a report whose read fails.
  const gone = randomUUID()
  const link = new URL(stageUrl)
  link.hash = `#v2/${runTok}.${gone},${reportTok}.${reportId}`
  const reportRead = new RegExp(`/api/v1/reports/${reportId}/?(\\?.*)?$`)
  await page.route(reportRead, (route) =>
    route.fulfill({ status: 500, json: { detail: "Internal Server Error" } }),
  )
  // A blank page first, so the link is a fresh load and not a hash change on a warm query cache.
  await page.goto("about:blank")
  await page.goto(link.toString())
  await expect(page.getByText("This run no longer exists")).toBeVisible()
  await expect(page.getByText("Could not load this report")).toBeVisible({
    timeout: 30_000,
  })
  await page.waitForLoadState("networkidle")
  await captureAll(page, "pane-states")
  await page.unroute(reportRead)

  // The route fallback, held by delaying the project read.
  const releaseProject = await holdRequests(page, /\/api\/v1\/projects\/[^/?]+/)
  // Every surface read stays pending too, so each pane shows its skeleton and not a half-loaded body.
  const releaseSurfaces = await holdRequests(
    page,
    /\/api\/v1\/(reports|runs|maps|boards|networks)\b|\/api\/v1\/projects\/[^/?]+\/(networks|boards|maps|runs|reports)\b/,
  )
  await captureAll(
    page,
    "loading",
    async () => {
      await page.goto(`/projects/${projectId}`, {
        waitUntil: "domcontentloaded",
      })
      // Skeletons show at once; the shot waits for them, not for a timer.
      await expect(page.locator("[aria-busy=true] .animate-pulse").first()).toBeVisible()
      // The shot waits for a skeleton in every pane, none may be blank or half loaded.
      const panes = page.locator("[data-group-id]")
      const count = await panes.count()
      for (let i = 0; i < count; i++) {
        await expect(panes.nth(i).locator("[data-slot=skeleton]").first()).toBeVisible()
      }
    },
    { loading: true },
  )
  await releaseSurfaces()
  await releaseProject()

  await page.goto("/projects")
  await page.waitForLoadState("networkidle")
  await captureAll(page, "projects")

  await captureAll(page, "global-projects")

  const projectsList = /\/api\/v1\/projects\/(\?.*)?$/

  // The shell and the lazy page chunk mount first; only then is the list request held, and the
  // page is reached by a client-side link, so the boarded page card shows its loading table.
  await page.goto("/admin/users")
  await page.waitForLoadState("networkidle")
  const releaseProjects = await holdRequests(page, projectsList)
  await page.getByRole("link", { name: "PyPSA - all projects" }).click()
  await expect(page).toHaveURL(/\/projects$/)
  await captureAll(page, "global-projects-loading", undefined, {
    loading: true,
  })
  await releaseProjects()

  const usersList = /\/api\/v1\/admin\/users(\?.*)?$/
  await page.goto("/admin/sessions")
  await page.waitForLoadState("networkidle")
  const releaseAdmin = await holdRequests(page, usersList)
  await page.getByRole("tablist", { name: "Resources" }).getByRole("tab", { name: "Users" }).click()
  await expect(page).toHaveURL(/\/admin\/users$/)
  await captureAll(page, "global-admin-loading", undefined, { loading: true })
  await releaseAdmin()

  await stubAdminUsage(page)
  await page.goto("/admin/users")
  await page.waitForLoadState("networkidle")
  const resources = (
    await page.getByRole("tablist", { name: "Resources" }).getByRole("tab").allInnerTexts()
  ).map((label) => label.trim().toLowerCase())
  expect(resources.length).toBeGreaterThan(0)
  expect(resources).toContain("users")
  for (const resource of resources) {
    await page.goto(`/admin/${resource}`)
    await page.waitForLoadState("networkidle")
    await captureAll(page, `global-admin-${resource}`)
  }

  await stubEmptyList(page, /\/api\/v1\/admin\/sessions(\?.*)?$/)
  await page.goto("/admin/sessions")
  await page.waitForLoadState("networkidle")
  await captureAll(page, "global-admin-empty")
  await page.unroute(/\/api\/v1\/admin\/sessions(\?.*)?$/)

  await page.goto(`/no-such-page-${suffix}`)
  await page.waitForLoadState("networkidle")
  await captureAll(page, "global-404")
})

test("capture the admin denied state", async ({ browser, request, baseURL }) => {
  const username = `member-${randomUUID().slice(0, 8)}`
  const password = SIGNUP_PASSWORD
  const created = await request.post("/api/v1/admin/users", {
    data: {
      username,
      email: `${username}@example.com`,
      password,
      role: "member",
    },
  })
  expect(created.status(), await created.text()).toBe(201)

  const context = await browser.newContext({
    baseURL,
    storageState: { cookies: [], origins: [] },
  })
  const page = await context.newPage()
  await page.goto("/login")
  await page.getByLabel("Username or email").fill(username)
  await page.getByLabel("Password", { exact: true }).fill(password)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()
  await expect(page).toHaveURL(/\/projects/)
  await page.goto("/admin/users")
  await expect(page.getByText("Access denied")).toBeVisible()
  await captureAll(page, "global-admin-denied")
  await context.close()
})

test.describe("signed-out auth pages", () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  const fillRegister = async (page: Page) => {
    await page.getByLabel("Username").fill("ada")
    await page.getByLabel("Email").fill("ada@example.com")
    await page.getByLabel("Password", { exact: true }).fill(SIGNUP_PASSWORD)
    await page.getByRole("button", { name: "Create account" }).click()
  }

  test("login", async ({ page, request }) => {
    fs.mkdirSync(OUTPUT_DIR, { recursive: true })
    await ensureUser(request)
    await page.goto("/login")
    await expect(page.getByRole("heading", { name: "Sign in to your account" })).toBeVisible()
    await captureAll(page, "auth-login")

    await page.getByLabel("Username or email").fill(E2E_USER.username)
    await page.getByLabel("Password", { exact: true }).fill("not-the-password")
    await page.getByRole("button", { name: "Sign in", exact: true }).click()
    await expect(page.getByText("Incorrect username or password.")).toBeVisible()
    await captureAll(page, "auth-login-error")
  })

  test("register", async ({ page, request }) => {
    await ensureUser(request)
    await stubAuthConfig(page, {
      registration_enabled: true,
      setup_required: false,
    })
    await page.goto("/register")
    await expect(page.getByLabel("Username")).toBeVisible()
    await captureAll(page, "auth-register")

    for (const [stem, outcome] of [
      ["auth-register-sent", "verify_email"],
      ["auth-register-created", "active"],
    ] as const) {
      await page.route(/\/api\/v1\/auth\/register$/, (route) =>
        route.fulfill({ status: 201, json: { outcome } }),
      )
      await page.goto("/register")
      await fillRegister(page)
      await expect(page.getByRole("button", { name: "Create account" })).toBeHidden()
      await captureAll(page, stem)
      await page.unroute(/\/api\/v1\/auth\/register$/)
    }
  })

  test("verify", async ({ page, request }) => {
    await ensureUser(request)
    const verifyUrl = /\/api\/v1\/auth\/verify$/
    await page.goto("/verify?token=design-token")
    await expect(page.getByRole("button", { name: "Confirm email" })).toBeVisible()
    await captureAll(page, "auth-verify")

    await page.route(verifyUrl, (route) => route.fulfill({ json: { status: "active" } }))
    await page.getByLabel("Password", { exact: true }).fill(SIGNUP_PASSWORD)
    await page.getByRole("button", { name: "Confirm email" }).click()
    await expect(page.getByRole("heading", { name: "Email confirmed" })).toBeVisible()
    await captureAll(page, "auth-verify-done")
    await page.unroute(verifyUrl)

    await page.route(verifyUrl, (route) =>
      route.fulfill({
        status: 400,
        json: {
          detail: "Link invalid or expired",
          code: "verification_token_invalid",
        },
      }),
    )
    await page.goto("/verify?token=design-token")
    await page.getByLabel("Password", { exact: true }).fill(SIGNUP_PASSWORD)
    await page.getByRole("button", { name: "Confirm email" }).click()
    await expect(page.getByRole("heading", { name: "Link invalid or expired" })).toBeVisible()
    await captureAll(page, "auth-verify-expired")
  })

  test("setup", async ({ page }) => {
    await stubAuthConfig(page, { enabled: true, setup_required: true })
    await page.goto("/setup")
    await page.waitForLoadState("networkidle")
    await expect(page).toHaveURL(/\/setup$/)
    await captureAll(page, "auth-setup")
  })
})
