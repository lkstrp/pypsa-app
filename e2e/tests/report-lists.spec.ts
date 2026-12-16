/**
 * Bullet and numbered lists in a report show their markers.
 *
 * The report is seeded through the API; the browser only checks the computed
 * list style of the rendered items, which Tailwind's preflight resets to none.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

test("report bullet lists show discs and numbered lists show decimals", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-lists-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const report = await request.post("/api/v1/reports/", {
    data: {
      name: `e2e-lists-${suffix}`,
      project_id: projectId,
      markdown: "Intro\n\n- alpha\n- beta\n\n1. one\n2. two\n",
    },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  await page.goto(`/projects/${projectId}/reports/${reportId}`)

  const bullet = page.locator(".report-doc .ProseMirror ul li").first()
  const numbered = page.locator(".report-doc .ProseMirror ol li").first()
  await expect(bullet).toBeVisible()
  await expect(numbered).toBeVisible()
  await expect(bullet).toHaveCSS("list-style-type", "disc")
  await expect(numbered).toHaveCSS("list-style-type", "decimal")
})
