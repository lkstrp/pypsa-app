/**
 * A web link in a report's text is underlined; a reference chip is not.
 *
 * The report is seeded through the API; the browser only checks the computed
 * decoration, which Tailwind's preflight resets to inherit on every anchor.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { createDocument } from "../helpers/api"

test("report links are underlined and reference chips are not", async ({ page, request }) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-links-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const targetId = await createDocument(request, projectId, "report", `e2e-target-${suffix}`, {
    markdown: "Target\n",
  })
  const reportId = await createDocument(request, projectId, "report", `e2e-links-${suffix}`, {
    markdown: `Some prose with [the source](https://example.com/data) and :report{id="${targetId}"}.\n`,
  })

  await page.goto(`/projects/${projectId}/reports/${reportId}`)

  const link = page.locator('.report-doc .ProseMirror a[href="https://example.com/data"]')
  const chip = page.locator(".report-doc .ProseMirror [data-node-view-wrapper] a")
  await expect(link).toBeVisible()
  await expect(chip).toBeVisible()
  await expect(link.locator("..")).toHaveCSS("text-decoration-line", "none")
  await expect(chip).toHaveCSS("text-decoration-line", "none")
  await expect(link).toHaveCSS("text-decoration-line", "underline")
})
