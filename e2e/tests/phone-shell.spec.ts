/**
 * The phone shell's slim bar, sidebar drawer, inspector sheet and projects page
 * (lkslab/pypsa-app#1699).
 */
import { randomUUID } from "node:crypto"
import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test"

import { createDocument } from "../helpers/api"
import { drawer, openDrawer, phoneBar, rail, tabsSwitch } from "../helpers/shell"

const PHONE = { width: 390, height: 844 }

test.use({ viewport: PHONE })

async function createProject(request: APIRequestContext, name: string): Promise<string> {
  const project = await request.post("/api/v1/projects/", { data: { name } })
  expect(project.status(), await project.text()).toBe(201)
  return ((await project.json()) as { id: string }).id
}

async function rightEdge(locator: Locator): Promise<number> {
  const box = await locator.boundingBox()
  if (!box) throw new Error(`${String(locator)} not rendered`)
  return box.x + box.width
}

const isClipped = (locator: Locator) => locator.evaluate((el) => el.scrollWidth > el.clientWidth)

const chat = (page: Page) => page.getByRole("region", { name: "Chat", exact: true })

test("a project: drawer, place switch and inspector", async ({ page, request }) => {
  const suffix = randomUUID().slice(0, 8)
  const name = `Minimal PyPSA-Eur Validator Run ${suffix}`
  const projectId = await createProject(request, name)
  const title = `e2e-report-${suffix}`
  const reportId = await createDocument(request, projectId, "report", title, {
    markdown: `## First part\n\n${"Findings. ".repeat(400)}\n\n## Second part\n\nThe end.`,
  })
  const pill = page.locator(`[data-pill="report:${reportId}"]`)
  const sidebar = drawer(page)
  const explorer = sidebar.getByRole("region", { name: "Explorer", exact: true })

  await page.goto(`/projects/${projectId}`)
  // A project with content opens on its tabs, not on the chat.
  await expect(tabsSwitch(page)).toHaveAttribute("aria-pressed", "true")

  await openDrawer(page)
  await sidebar.getByRole("button", { name: "Explorer", exact: true }).click()
  // The card ends where its view does, at their desktop widths.
  await expect
    .poll(async () => (await rightEdge(sidebar)) - (await rightEdge(explorer)))
    .toBeLessThanOrEqual(1)
  await explorer.getByRole("button", { name: title }).click()
  await expect(sidebar).toBeHidden()
  await expect(pill).toBeVisible()
  await expect(tabsSwitch(page)).toHaveAttribute("aria-pressed", "true")

  // The title is the project's name, cut so that the switch stays inside the window.
  const projectName = phoneBar(page).getByText(name, { exact: true })
  await expect(projectName).toBeVisible()
  expect(await isClipped(projectName)).toBe(true)
  expect(await rightEdge(tabsSwitch(page))).toBeLessThanOrEqual(PHONE.width)

  await openDrawer(page)
  await expect(explorer).toBeVisible()
  await page.keyboard.press("Escape")
  await expect(sidebar).toBeHidden()

  await phoneBar(page).getByRole("button", { name: "Chat", exact: true }).click()
  await expect(chat(page)).toBeVisible()
  await expect(pill).toBeHidden()
  // The chat is a card, and its panel leaves room for the edge and shadow painted outside it.
  await expect(chat(page)).not.toHaveCSS("box-shadow", "none")
  await expect(chat(page).locator("..")).toHaveCSS("overflow-x", "clip")
  await tabsSwitch(page).click()
  await expect(pill).toBeVisible()
  await expect(chat(page)).toBeHidden()

  const inspector = page.getByRole("dialog", { name: "Inspector" })
  const open = page.getByRole("button", { name: "Inspector", exact: true })
  await open.click()
  await expect(inspector.getByRole("heading", { name: "Outline" })).toBeVisible()
  await inspector.getByRole("button", { name: "Close", exact: true }).click()
  await expect(inspector).toBeHidden()
  await open.click()
  await inspector.getByRole("button", { name: "Second part" }).click()
  await expect(inspector).toBeHidden()
  await expect(page.getByRole("heading", { name: "Second part" })).toBeInViewport()

  // The desktop opened no view of its own for what the drawer showed.
  await page.setViewportSize({ width: 1280, height: 800 })
  await expect(rail(page)).toBeVisible()
  await expect(page.getByRole("region", { name: "Explorer", exact: true })).toHaveCount(0)
})

test("outside a project the bar holds the rail and the table fits", async ({ page, request }) => {
  const suffix = randomUUID().slice(0, 8)
  const key = `e2e-phone-${suffix}`
  const name = `${key} ${"a quite ordinary descriptive project title ".repeat(3).trim()}`
  const projectId = await createProject(request, name)
  const path = `/home/modeller/checkouts/${"a-deeply-nested-directory/".repeat(4)}${key}`
  // Only local mode registers directories, so the stack's project is given a path here.
  await page.route(/\/api\/v1\/projects\/?(\?.*)?$/, async (route) => {
    if (route.request().method() !== "GET") return route.continue()
    const response = await route.fetch()
    const body = (await response.json()) as { data: { id: string; path?: string | null }[] }
    for (const project of body.data) if (project.id === projectId) project.path = path
    await route.fulfill({ response, json: body })
  })

  // Through the drawer's switcher, the way from a project to the projects page.
  await page.goto(`/projects/${projectId}`)
  await openDrawer(page)
  await drawer(page).getByRole("button", { name: "Switch project" }).click()
  await page.getByText("All projects").click()
  await expect(page).toHaveURL(/\/projects$/)
  await expect(drawer(page)).toBeHidden()

  const bar = rail(page)
  await expect(phoneBar(page).getByRole("navigation", { name: "Rail" })).toBeVisible()
  for (const entry of ["Start", "Projects", "Settings"]) {
    await expect(bar.getByRole("link", { name: entry, exact: true })).toBeVisible()
  }
  await expect(bar.getByRole("button", { name: "Search and commands" })).toBeVisible()
  await expect(bar.getByRole("button", { name: /^Account/ })).toBeVisible()
  await expect(page.getByRole("button", { name: "Open sidebar" })).toHaveCount(0)

  await page.getByPlaceholder("Search projects…").fill(key)
  const nameLine = page.getByText(name, { exact: true })
  await expect(nameLine).toBeVisible()
  await expect(page.getByText(path, { exact: true })).toBeVisible()
  await expect(page.getByRole("columnheader", { name: "Created" })).toBeInViewport({ ratio: 1 })
  const row = page.locator("tbody tr").filter({ hasText: name })
  await expect(row.getByRole("button", { name: "Project actions" })).toBeInViewport({ ratio: 1 })
  const sideways = await page
    .locator('[data-slot="table-container"]')
    .evaluate((el) => el.scrollWidth - el.clientWidth)
  expect(sideways).toBeLessThanOrEqual(0)
  expect(await isClipped(nameLine)).toBe(true)
})
