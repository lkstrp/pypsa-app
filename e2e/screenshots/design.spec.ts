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
import { expect, test, type APIRequestContext, type Page, type Route } from "@playwright/test"

import {
  createDocument,
  documentPath,
  fillFixtureWorkflow,
  E2E_USER,
  ensureUser,
  importFixtureNetwork,
  submitFixtureRun,
  waitForRunSettled,
} from "../helpers/api"
import {
  stubAssistantReply,
  stubAssistantSession,
  stubAssistantTimeline,
  type AssistantTimeline,
} from "../helpers/assistant"
import { createNetworkMap, growGlyphs, openNetworkMap } from "../helpers/map"
import {
  drawer,
  expectChatOnly,
  openDrawer,
  openPalette,
  openView,
  phoneBar,
  rail,
  tabsSwitch,
} from "../helpers/shell"

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
]
const PHONE = { width: 390, height: 844 }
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

const LAYOUT_REPLY = "I opened the report, the run, the map and the network."

const RUN_TIMEOUT_MS = 10 * 60_000

// The workflow fill, the run on a cold stack and the capture passes.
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
        no_limit: false,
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
          no_limit: i === 2,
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
  await fillFixtureWorkflow(request, projectId)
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
  const mapId = await createDocument(request, projectId, "map", `Design map ${suffix}`, {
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
  })

  // `installed_capacity` needs no optimization results, so the fixture's unsolved network draws.
  const directive =
    `::chart{source="statistics" form="bar" networks='${JSON.stringify([network.path])}' ` +
    `query='${JSON.stringify({ metric: "installed_capacity" })}'}`
  const reportId = await createDocument(request, projectId, "report", `Design report ${suffix}`, {
    markdown: `Installed capacity of the fixture network.\n\n${REPORT_BODY}\n\n${directive}`,
  })

  // Four more reports with long names, so the tab strip overflows.
  const extraNames = [
    "Hydrogen iron making siting, draft",
    "DE-GB interconnector: cost-benefit",
    "Offshore wind curtailment by bus, 2030",
    "Storage dispatch under the CO2 cap",
  ].map((name) => `${name} ${suffix}`)
  for (const name of extraNames) {
    await createDocument(request, projectId, "report", name, { markdown: "Placeholder." })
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
        text: LAYOUT_REPLY,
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
  await expectChatOnly(page)
  await page.waitForLoadState("networkidle")
  await expect(
    page.getByTestId("assistant-header").getByRole("button", { name: "History" }),
  ).toBeVisible()
  await expect(
    page.getByTestId("assistant-header").getByRole("button", { name: "New conversation" }),
  ).toHaveCount(0)
  await captureAll(page, "chat-only")

  await page.goto(`/projects/${projectId}`)
  await expectChatOnly(page)
  await openPalette(page)
  await page.getByRole("option", { name: "Home", exact: true }).click()
  await expect(page.locator('[data-pill^="home:"]')).toBeVisible()
  await page.waitForLoadState("networkidle")
  await captureAll(page, "home")
  // Closed again, so the reply's layout lands on an empty stage.
  await page.locator('[data-pill^="home:"]').click({ button: "right" })
  await page.getByRole("menuitem", { name: "Close", exact: true }).click()
  await expectChatOnly(page)
  release()

  await expect(page.getByText(LAYOUT_REPLY)).toBeVisible()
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

  // Each rail view beside the stage, closed again after its shot.
  for (const [name, stem] of [
    ["Explorer", "view-explorer"],
    ["Chats", "view-chats"],
  ] as const) {
    const view = await openView(page, name)
    await captureAll(page, stem)
    await view.getByRole("button", { name: "Close", exact: true }).click()
    await expect(view).toHaveCount(0)
  }
  await page.locator(`[data-pill^="report:"]`).click()

  // The report's inspector column, light and dark at 1280. Closed again so later captures stay as they were.
  await page.setViewportSize(VIEWPORTS[0])
  await page.getByRole("button", { name: "Inspector" }).click()
  for (const label of ["Outline", "Properties", "Linked"]) {
    await expect(page.getByText(label, { exact: true }).first()).toBeVisible()
  }
  await captureAll(page, "report-inspector", undefined, { viewports: [VIEWPORTS[0]] })

  // The window closes the Explorer beside the open inspector, and its rail icon says so.
  const explorerButton = rail(page).getByRole("button", { name: "Explorer", exact: true })
  await explorerButton.click()
  await expect(page.getByRole("region", { name: "Explorer", exact: true })).toHaveCount(0)
  await captureAll(page, "view-closed-by-window", undefined, { viewports: [VIEWPORTS[0]] })
  await explorerButton.click()

  // A narrow window, where the inspector and the chat each open over the content.
  const narrow = { width: 800, height: 800 }
  await page.setViewportSize(narrow)
  await expect(page.getByText("Properties", { exact: true })).toHaveCount(0)
  await page.getByRole("button", { name: "Inspector" }).click()
  await expect(page.getByText("Properties", { exact: true })).toBeVisible()
  await captureAll(page, "inspector-floating", undefined, { viewports: [narrow] })
  await page.getByRole("button", { name: "Inspector" }).click()
  await page.keyboard.press("ControlOrMeta+J")
  await expect(page.getByRole("button", { name: "Hide chat" })).toBeVisible()
  await captureAll(page, "chat-floating", undefined, { viewports: [narrow] })
  await page.keyboard.press("ControlOrMeta+J")
  await expect(page.getByRole("button", { name: "Show chat" })).toBeVisible()

  await page.setViewportSize(VIEWPORTS[0])
  await page.getByRole("button", { name: "Inspector" }).click()
  await expect(page.getByText("Properties", { exact: true })).toHaveCount(0)
  const stageUrl = page.url()

  // A third group needs about 1532 px of window.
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
  await openPalette(page)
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

  const openCommand = (query?: string) => async () => {
    await page.keyboard.press("Escape")
    await openPalette(page)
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
  const workUrl = page.url()
  const sectionNav = page.getByRole("tablist", { name: "Settings sections" })
  const openSettings = async (section: string) => {
    await page.goto(`/settings/${section}`)
    await sectionNav.waitFor()
  }
  await page.goto("/settings")
  await sectionNav.waitFor()
  const sections = (await sectionNav.getByRole("tab").allInnerTexts()).map((label) =>
    label.trim().toLowerCase().replaceAll(" ", "-"),
  )
  expect(sections.length).toBeGreaterThan(0)
  for (const section of sections) {
    // Named after the board ids, where `assistant-model` is `model`.
    const name = section === "assistant-model" ? "model" : section
    await captureAll(page, `settings-${name}`, () => openSettings(section))
  }
  await page.goto(workUrl)
  await expect(page.locator("[data-group-id]").first()).toBeVisible()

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
    // The results load after the query, and an Enter before them does nothing.
    await page.getByRole("option", { name }).waitFor()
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
  const reportRead = new RegExp(`${documentPath(projectId, reportId)}/?(\\?.*)?$`)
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
  await rail(page).getByRole("link", { name: "Projects" }).click()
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

const EFFECT_OLD = "Cost is low today. Next is fine."
const EFFECT_NEW = "Cost is high today. Next is fine."

/** A report of one sentence and one statistics chart, a map of the network and a stubbed chat beside them. */
async function seedEffects(request: APIRequestContext, page: Page) {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `Design effects ${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `design-effects-${suffix}`)

  const chart = (form: string) =>
    `::chart{source="statistics" form="${form}" networks='${JSON.stringify([network.path])}' ` +
    `query='${JSON.stringify({ metric: "installed_capacity" })}'}`
  const name = `Design effects report ${suffix}`
  const reportId = await createDocument(request, projectId, "report", name, {
    markdown: `${EFFECT_OLD}\n\n${chart("bar")}`,
  })

  const mapId = await createNetworkMap(
    request,
    projectId,
    network.path,
    `Design effects map ${suffix}`,
  )

  const timeline = await stubAssistantTimeline(page, { projectId, name: "Design effects chat" })
  timeline.seed({
    id: randomUUID(),
    role: "user",
    parts: [{ type: "text", text: "Change the cost sentence and the chart" }],
  })
  return { projectId, mapId, report: { id: reportId, projectId, name }, timeline, chart }
}

/** Saves `markdown` the way the agent does, then announces it on the stream so the open report adopts it. */
async function agentSavesReport(
  request: APIRequestContext,
  timeline: AssistantTimeline,
  report: { id: string; projectId: string; name: string },
  markdown: string,
  messageId: string,
) {
  const saved = await request.put(documentPath(report.projectId, report.id), {
    data: { kind: "report", version: 1, body: { markdown } },
  })
  expect(saved.status(), await saved.text()).toBe(200)
  const { version } = (await saved.json()) as { version: { number: number } }
  await timeline.part(messageId, 0, {
    type: "document-ref",
    name: report.name,
    document_id: report.id,
    kind: "report",
    version: version.number,
  })
}

/** One shot per colour scheme at the first viewport. The stub chat's stream reconnects, so the network never idles. */
async function shootSchemes(page: Page, stem: string) {
  await page.setViewportSize(VIEWPORTS[0])
  for (const colorScheme of SCHEMES) {
    await page.emulateMedia({ colorScheme })
    await page.mouse.move(1, 1)
    await page.waitForTimeout(500)
    await page.screenshot({
      path: path.join(OUTPUT_DIR, `${stem}-${VIEWPORTS[0].width}-${colorScheme}.png`),
      animations: "disabled",
    })
  }
}

// Runs under the project's reduced motion, so every change lands as its end state.
test("capture the end states of a changed report, chart and map", async ({ page, request }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })
  const { projectId, mapId, report, timeline, chart } = await seedEffects(request, page)

  await page.goto(`/projects/${projectId}/reports/${report.id}`)
  await expect(page.getByText(EFFECT_OLD)).toBeVisible()
  const messageId = randomUUID()
  await timeline.message({ id: messageId, role: "assistant", status: "streaming", parts: [] })
  // The old chart stays drawn while the new one loads, so wait for the new form's own render.
  const rendered = page.waitForResponse(
    (r) =>
      r.url().endsWith("/api/v1/charts/render") &&
      r.request().postDataJSON().definition.form === "stacked_bar",
  )
  await agentSavesReport(
    request,
    timeline,
    report,
    `${EFFECT_NEW}\n\n${chart("stacked_bar")}`,
    messageId,
  )
  await expect(page.getByText(EFFECT_NEW)).toBeVisible()
  await expect(page.locator(".agent-caret-tag")).toHaveCount(0)
  // A drawn chart, no placeholder still pulsing and no error frame (a refused definition or a failed render).
  const node = page.locator('[data-type="chartDirective"]')
  expect((await rendered).status()).toBe(200)
  await expect(node.locator("canvas")).toBeVisible({ timeout: 30_000 })
  await expect(node.locator(".animate-pulse")).toHaveCount(0, { timeout: 30_000 })
  await expect(node.locator('[role="alert"]')).toHaveCount(0)
  await expect(node.getByText("definition is incomplete")).toHaveCount(0)
  await shootSchemes(page, "effects-report")

  await openNetworkMap(page, projectId, mapId)
  await growGlyphs(page)
  await shootSchemes(page, "effects-map")
})

test.describe("the report caret", () => {
  // The one frame that needs motion on: the replay plays only without reduced motion.
  test.use({ reducedMotion: "no-preference" })

  test("capture the caret mid-replay", async ({ page, request }) => {
    fs.mkdirSync(OUTPUT_DIR, { recursive: true })
    const { projectId, report, timeline, chart } = await seedEffects(request, page)
    // Installed before the page loads, so every timer of the app is the clock's.
    await page.clock.install()

    await page.goto(`/projects/${projectId}/reports/${report.id}`)
    await expect(page.getByText(EFFECT_OLD)).toBeVisible()
    // A chart still loading when time stops would stay a placeholder in the shot.
    await expect(page.locator('[data-type="chartDirective"] canvas')).toBeVisible({
      timeout: 30_000,
    })
    expect(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(
      false,
    )
    const messageId = randomUUID()
    await timeline.message({ id: messageId, role: "assistant", status: "streaming", parts: [] })
    // The stream reconnects on a timer, so the next frame needs the reconnect done before time stops.
    await timeline.synced()
    const now = await page.evaluate(() => Date.now())
    await page.clock.pauseAt(now + 1000)
    await agentSavesReport(request, timeline, report, `${EFFECT_NEW}\n\n${chart("bar")}`, messageId)
    // The refetch reaches the editor through timers, so time moves in small steps until the tag shows.
    await expect(async () => {
      await page.clock.runFor(20)
      await expect(page.locator(".agent-caret-tag")).toHaveText("Agent", { timeout: 100 })
    }).toPass({ timeout: 15_000 })
    // The replay starts on its first 16 ms frame, so step up to the end of the selection sweep
    // (`MOTION.caret.selectMs`, 650), then frame by frame until the old words are gone. One frame
    // more and the first one or two characters are typed.
    await page.clock.runFor(630)
    await expect(async () => {
      await page.clock.runFor(16)
      await expect(page.locator(".agent-caret-old")).toHaveCount(0, { timeout: 100 })
    }).toPass({ timeout: 15_000 })
    await page.clock.runFor(16)
    await shootSchemes(page, "effects-report-caret")
  })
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

    for (const [stem, mail, text] of [
      ["auth-login-with-mail", true, "Forgot your password?"],
      ["auth-login-no-mail", false, "Ask your administrator for a new password."],
    ] as const) {
      await stubAuthConfig(page, { password_reset_by_mail: mail })
      await page.goto("/login")
      await expect(page.getByText(text)).toBeVisible()
      await captureAll(page, stem)
      await page.unroute(VERSION_URL)
    }
  })

  test("forgot password", async ({ page, request }) => {
    await ensureUser(request)
    await stubAuthConfig(page, { password_reset_by_mail: false })
    await page.goto("/forgot-password")
    await expect(page.getByText("Ask your administrator for a new password.")).toBeVisible()
    await captureAll(page, "auth-forgot-no-mail")
    await page.unroute(VERSION_URL)

    await stubAuthConfig(page, { password_reset_by_mail: true })
    await page.goto("/forgot-password")
    await expect(page.getByLabel("Email")).toBeVisible()
    await captureAll(page, "auth-forgot")

    await page.route(/\/api\/v1\/auth\/forgot-password$/, (route) => route.fulfill({ status: 204 }))
    await page.getByLabel("Email").fill("ada@example.com")
    await page.getByRole("button", { name: "Send link" }).click()
    await expect(page.getByRole("heading", { name: "Check your inbox" })).toBeVisible()
    await captureAll(page, "auth-forgot-sent")
  })

  test("reset password", async ({ page, request }) => {
    await ensureUser(request)
    await stubAuthConfig(page, { password_reset_by_mail: true })
    const resetUrl = /\/api\/v1\/auth\/reset-password$/
    const password = "a few plain words"
    await page.goto("/reset-password#token=design-token")
    await expect(page.getByRole("button", { name: "Change password" })).toBeVisible()
    await captureAll(page, "auth-reset")

    await page.route(resetUrl, (route) =>
      route.fulfill({
        status: 422,
        json: {
          detail: "This link is not valid any more. Ask for a new one.",
          code: "password_reset_token_invalid",
        },
      }),
    )
    await page.getByLabel("New password", { exact: true }).fill(password)
    await page.getByRole("button", { name: "Change password" }).click()
    await expect(
      page.getByRole("heading", { name: "This link is not valid any more" }),
    ).toBeVisible()
    await captureAll(page, "auth-reset-expired")
    await page.unroute(resetUrl)

    await page.route(resetUrl, (route) => route.fulfill({ status: 204 }))
    await page.reload()
    await page.getByLabel("New password", { exact: true }).fill(password)
    await page.getByRole("button", { name: "Change password" }).click()
    await expect(page.getByRole("heading", { name: "Your password is changed" })).toBeVisible()
    await captureAll(page, "auth-reset-done")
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
    await expect(page.getByRole("button", { name: "Finish sign-up" })).toBeVisible()
    await captureAll(page, "auth-verify")

    await page.route(verifyUrl, (route) => route.fulfill({ json: { status: "pending" } }))
    await page.getByLabel("Password", { exact: true }).fill(SIGNUP_PASSWORD)
    await page.getByRole("button", { name: "Finish sign-up" }).click()
    await expect(page.getByRole("heading", { name: "Your account is waiting" })).toBeVisible()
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
    await page.getByRole("button", { name: "Finish sign-up" }).click()
    await expect(
      page.getByRole("heading", { name: "This link is not valid any more" }),
    ).toBeVisible()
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

test("capture the phone reference screenshots", async ({ page, request }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })
  await page.setViewportSize(PHONE)
  const capture = (stem: string) => captureAll(page, stem, undefined, { viewports: [PHONE] })

  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `Design phone ${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `design-phone-net-${suffix}`)
  const report = `Design report ${suffix}`
  await createDocument(request, projectId, "report", report, {
    markdown: `## Capacities\n\n${REPORT_BODY}\n\n## Next steps\n\nSolve the network.`,
  })
  const second = `Offshore wind curtailment ${suffix}`
  await createDocument(request, projectId, "report", second, { markdown: "Placeholder." })
  await stubAssistantSession(page, {
    projectId,
    name: "Capacity overview",
    messages: [
      { role: "user", parts: [{ type: "text", text: "What is installed today?" }] },
      {
        role: "assistant",
        parts: [{ type: "text", text: "Wind leads with 12 GW, ahead of solar and gas." }],
      },
    ],
  })

  await page.goto(`/projects/${projectId}`)
  const explorer = drawer(page).getByRole("region", { name: "Explorer", exact: true })
  for (const row of [second, network.name, report]) {
    await openDrawer(page)
    await drawer(page).getByRole("button", { name: "Explorer", exact: true }).click()
    await explorer.getByRole("button", { name: row }).click()
    await expect(drawer(page)).toBeHidden()
  }
  await expect(tabsSwitch(page)).toHaveText(/3/)
  await expect(page.getByRole("table").first()).toBeVisible()
  await capture("phone-content")

  await page.getByRole("button", { name: "Inspector", exact: true }).click()
  const inspector = page.getByRole("dialog", { name: "Inspector" })
  await expect(inspector.getByRole("heading", { name: "Outline" })).toBeVisible()
  await capture("phone-inspector")
  await inspector.getByRole("button", { name: "Close", exact: true }).click()

  await phoneBar(page).getByRole("button", { name: "Chat", exact: true }).click()
  await expect(page.getByText("Wind leads with 12 GW", { exact: false })).toBeVisible()
  await capture("phone-chat")

  await openDrawer(page)
  await expect(explorer.getByRole("button", { name: report })).toBeVisible()
  await capture("phone-drawer")
  await drawer(page).getByRole("button", { name: "Switch project" }).click()
  await expect(page.getByText("All projects")).toBeVisible()
  await capture("phone-switcher")

  await page.goto("/projects/new")
  await expect(page.getByRole("heading", { name: "What do you want to model?" })).toBeVisible()
  await capture("phone-start")
  await page.goto("/projects")
  await expect(page.getByRole("button", { name: "Project actions" }).first()).toBeVisible()
  await capture("phone-projects")
})
