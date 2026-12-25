/** The desktop rail on a short window, and the undo pair. */
import { randomUUID } from "node:crypto"
import { expect, test, type APIRequestContext, type Locator } from "@playwright/test"

import { createDocument } from "../helpers/api"
import { expectChatOnly, openPalette, rail } from "../helpers/shell"

async function createProject(request: APIRequestContext): Promise<string> {
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-rail-${randomUUID().slice(0, 8)}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  return ((await project.json()) as { id: string }).id
}

async function bottom(locator: Locator): Promise<number> {
  const box = await locator.boundingBox()
  if (!box) throw new Error(`${String(locator)} not rendered`)
  return box.y + box.height
}

test.describe("the smallest desktop window", () => {
  // The narrowest width that still has a rail, and a short height.
  test.use({ viewport: { width: 768, height: 480 } })

  test("the rail fits without scrolling", async ({ page, request }) => {
    const projectId = await createProject(request)
    await page.goto(`/projects/${projectId}`)
    await expectChatOnly(page)

    const nav = rail(page)
    const account = nav.getByRole("button", { name: "Account" })
    await expect(account).toBeVisible()
    const overflow = await nav.evaluate((el) => el.scrollHeight - el.clientHeight)
    expect(overflow).toBeLessThanOrEqual(0)
    // The card is the nav's parent and clips, so a button past its edge is cut off.
    const card = nav.locator("xpath=..")
    expect(await bottom(account)).toBeLessThanOrEqual(await bottom(card))
    expect(await bottom(card)).toBeLessThanOrEqual(480)
  })
})

test.describe("desktop", () => {
  test.use({ viewport: { width: 1280, height: 800 } })

  test("undo and redo appear in the last group's header once there is history", async ({
    page,
    request,
  }) => {
    const projectId = await createProject(request)
    const title = `e2e-report-${randomUUID().slice(0, 8)}`
    await createDocument(request, projectId, "report", title, { markdown: "Findings." })
    await page.goto(`/projects/${projectId}`)
    await expectChatOnly(page)
    const undo = page.getByRole("button", { name: "Undo", exact: true })
    const redo = page.getByRole("button", { name: "Redo", exact: true })
    await expect(undo).toHaveCount(0)
    await expect(redo).toHaveCount(0)

    await openPalette(page)
    await page.getByRole("option", { name: "Home", exact: true }).click()
    const first = page.getByRole("region", { name: "Tab group 1" })
    await expect(first.getByRole("button", { name: "Undo", exact: true })).toBeEnabled()
    await expect(first.getByRole("button", { name: "Redo", exact: true })).toBeDisabled()

    // A second group to the right takes the pair over.
    await openPalette(page)
    await page.getByPlaceholder("Search commands").fill(title)
    await expect(page.getByRole("option", { name: title })).toBeVisible()
    await page.keyboard.press("ControlOrMeta+Enter")
    const last = page.getByRole("region", { name: "Tab group 2" })
    await expect(last.getByRole("button", { name: "Undo", exact: true })).toBeEnabled()
    await expect(last.getByRole("button", { name: "Redo", exact: true })).toBeVisible()
    await expect(undo).toHaveCount(1)
    await expect(redo).toHaveCount(1)
  })
})
