/** In a strip too narrow for its tabs, the "N more" pill stays whole and opens the list of the others. */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { createDocument } from "../helpers/api"

// The smallest phone: from md up the stage keeps every group too wide for the pill to be squeezed.
test.use({ viewport: { width: 320, height: 768 } })

test("the N more pill opens the hidden tabs in a narrow strip", async ({ page, request }) => {
  const key = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-tab-overflow-${key}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const reportIds: string[] = []
  for (const n of ["one", "two", "three"]) {
    const name = `Report ${n} with a long name ${key}`
    reportIds.push(await createDocument(request, projectId, "report", name))
  }
  for (const id of reportIds) {
    await page.goto(`/projects/${projectId}/reports/${id}`)
    await expect(page.locator(`[data-pill*="${id}"]`)).toHaveAttribute("aria-selected", "true")
  }

  await page.getByRole("tab", { name: "2 more" }).click({ timeout: 5_000 })
  await expect(page.locator("[data-tab-row]")).toHaveCount(2)
})
