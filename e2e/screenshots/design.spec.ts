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

const CHANGE_LINE = "Opened the report, run, map and network"

const RUN_TIMEOUT_MS = 10 * 60_000

// The workflow clone, the run on a cold stack and the capture passes.
test.setTimeout(RUN_TIMEOUT_MS + 10 * 60_000)

/**
 * Waits out the loaders a resize or a scheme switch can set off after the network went quiet.
 * The pause covers the delay before `Spinner` shows itself.
 */
async function settle(page: Page, { loading = false }: { loading?: boolean } = {}) {
  // Leftover hover and focus (a rail tooltip, a nav item, a hovered button) would show in the shot.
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
const METER_UNITS = { llm: "tokens", compute: "core-hours", exec: "calls" } as const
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
  options: { loading?: boolean } = {},
) {
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    for (const colorScheme of SCHEMES) {
      await page.emulateMedia({ colorScheme })
      if (prepare) await prepare()
      await settle(page, options)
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

  const pane = (tabs: { kind: string; id: string }[]) => ({ type: "pane", active: 0, tabs })
  // Held until Home is captured, since the reply's layout replaces the empty stage.
  const release = await stubAssistantReply(page, {
    projectId,
    name: "Design screenshots",
    prompt: "Open the report, the run, the map and the network",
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

  await stubMeUsage(page)
  await captureAll(page, "over-settings-usage", async () => {
    await page.keyboard.press("Escape")
    await rail.getByRole("button", { name: "Settings" }).click()
    const dialog = page.getByRole("dialog", { name: "Settings" })
    await dialog.getByRole("button", { name: "Usage", exact: true }).click()
    await expect(dialog.getByRole("heading", { name: "Usage" })).toBeVisible()
  })
  await page.keyboard.press("Escape")

  await captureAll(page, "global-projects")

  const projectsList = /\/api\/v1\/projects\/(\?.*)?$/
  await stubEmptyList(page, projectsList)
  await page.goto("/projects")
  await page.waitForLoadState("networkidle")
  await captureAll(page, "global-projects-empty")
  await page.unroute(projectsList)

  // The shell and the lazy page chunk mount first; only then is the list request held, and the
  // page is reached by a client-side link, so the boarded page card shows its loading table.
  await page.goto("/admin/users")
  await page.waitForLoadState("networkidle")
  const releaseProjects = await holdRequests(page, projectsList)
  await page.getByRole("link", { name: "PyPSA App" }).click()
  await expect(page).toHaveURL(/\/projects$/)
  await captureAll(page, "global-projects-loading", undefined, { loading: true })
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
    data: { username, email: `${username}@example.com`, password, role: "member" },
  })
  expect(created.status(), await created.text()).toBe(201)

  const context = await browser.newContext({
    baseURL,
    storageState: { cookies: [], origins: [] },
  })
  const page = await context.newPage()
  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })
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

  test.beforeEach(async ({ page }) => {
    await page.addInitScript(() => {
      window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
    })
  })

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
    await stubAuthConfig(page, { registration_enabled: true, setup_required: false })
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
        json: { detail: "Link invalid or expired", code: "verification_token_invalid" },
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
