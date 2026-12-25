/**
 * A long project name is cut with an ellipsis in both project lists, so the other columns stay in view.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

test.use({ viewport: { width: 1280, height: 800 } })

for (const route of ["/projects", "/admin/projects"]) {
  test(`a long project name keeps every column of ${route} in view`, async ({ page, request }) => {
    const key = `e2e-long-${randomUUID().slice(0, 8)}`
    const name = `${key} ${"a quite ordinary descriptive project title ".repeat(5).trim()}`
    // Long enough for the Description column to reach its own width cap.
    const description = "A description that is long enough to fill its column to the limit"
    const project = await request.post("/api/v1/projects/", { data: { name, description } })
    expect(project.status(), await project.text()).toBe(201)

    await page.goto(route)
    await page.getByPlaceholder("Search projects…").fill(key)
    const nameLine = page.getByText(name, { exact: true })
    await expect(nameLine).toBeVisible()
    await expect(page.locator("tbody tr")).toHaveCount(1)

    const table = await page.locator('[data-slot="table-container"]').evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }))
    expect(table.scrollWidth).toBeLessThanOrEqual(table.clientWidth)

    // The table must fit because the name is cut, not because the whole name had room.
    const line = await nameLine.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }))
    expect(line.scrollWidth).toBeGreaterThan(line.clientWidth)
  })
}
