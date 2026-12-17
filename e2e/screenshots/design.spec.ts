/**
 * Captures the reference screenshots for DESIGN.md section 10 from a real
 * deploy. Not part of `make test-e2e` or CI, since it needs its own account
 * (a shared stack may not hold the runs data a reference screenshot wants)
 * and skips outright unless that account is handed in through env vars.
 */
import fs from "node:fs"
import path from "node:path"
import { expect, test } from "@playwright/test"

const SCREENSHOT_USER = process.env.PYPSA_APP_SCREENSHOT_USER
const SCREENSHOT_PASSWORD = process.env.PYPSA_APP_SCREENSHOT_PASSWORD

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

test.skip(
  !SCREENSHOT_USER || !SCREENSHOT_PASSWORD,
  "set PYPSA_APP_SCREENSHOT_USER and PYPSA_APP_SCREENSHOT_PASSWORD",
)

test("capture design reference screenshots", async ({ page }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  await page.goto("/login")
  await page.getByLabel("Username or email").fill(SCREENSHOT_USER!)
  await page.getByLabel("Password", { exact: true }).fill(SCREENSHOT_PASSWORD!)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()
  await expect(page.getByRole("link", { name: "PyPSA App" })).toBeVisible()

  const runsResponse = await page.request.get("/api/v1/runs/?limit=1", {
    headers: { Accept: "application/json" },
  })
  const runs = await runsResponse.json()
  const run = Array.isArray(runs?.data) ? runs.data[0] : undefined
  const runId: string | undefined = run?.id
  const projectId: string | undefined = run?.project_id
  const shot = (stem: string, scheme: string) =>
    page.screenshot({ path: path.join(OUTPUT_DIR, `${stem}-${scheme}.png`), fullPage: false })
  const rail = page.getByRole("navigation", { name: "Rail" })

  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme })

    await page.goto("/projects")
    await page.waitForLoadState("networkidle")
    await shot("projects", colorScheme)
    // The Settings dialog opens from the rail over the projects list.
    await rail.getByRole("button", { name: "Settings" }).click()
    await page.getByRole("dialog", { name: "Settings" }).waitFor()
    await shot("settings", colorScheme)
    await page.keyboard.press("Escape")

    await page.goto("/admin/users")
    await page.waitForLoadState("networkidle")
    await shot("admin-users", colorScheme)

    if (!projectId) {
      test.info().annotations.push({
        type: "skip",
        description: "deploy has no run, so no project surfaces were captured",
      })
      continue
    }

    // An empty stage shows Home in its card, under the rail and title bar.
    await page.goto(`/projects/${projectId}`)
    await page.waitForLoadState("networkidle")
    await expect(page.locator("[data-empty-stage]")).toBeVisible()
    await shot("rail-title-bar-home", colorScheme)

    await rail.getByRole("button", { name: "Library" }).click()
    await page.getByRole("complementary", { name: "Library flyout" }).waitFor()
    await shot("flyout-library", colorScheme)

    await rail.getByRole("button", { name: "Activity" }).click()
    await page.getByRole("complementary", { name: "Activity flyout" }).waitFor()
    await shot("flyout-activity", colorScheme)
    await page.keyboard.press("Escape")

    await page.goto(`/projects/${projectId}/runs/${runId}`)
    await page.waitForLoadState("networkidle")
    await page.getByRole("button", { name: "On stage" }).click()
    await shot("on-stage", colorScheme)
    await page.keyboard.press("Escape")
    await shot("runs-runId", colorScheme)
    // The layout persists, so the next pass would find the run still on stage
    // instead of the empty stage it captures Home from.
    await page.getByRole("button", { name: "Close tab" }).click()
    await expect(page.locator("[data-empty-stage]")).toBeVisible()
  }
})
