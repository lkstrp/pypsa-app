/**
 * Task lists in a report render as checkboxes, and a read-only viewer cannot toggle them.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

test("task list checkboxes reflect the source and stay fixed for a viewer", async ({
  page,
  request,
  browser,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-tasks-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const reportUrl = (reportId: string) => `/projects/${projectId}/reports/${reportId}`

  const report = await request.post("/api/v1/reports/", {
    data: {
      name: `e2e-tasks-${suffix}`,
      project_id: projectId,
      markdown: "Intro\n\n- [ ] todo\n- [x] done\n",
    },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  let userId: string | undefined
  try {
    await page.goto(reportUrl(reportId))
    const list = page.locator('.report-doc .ProseMirror ul[data-type="taskList"]')
    await expect(list).toBeVisible()
    await expect(list).toHaveCSS("list-style-type", "none")
    const boxes = list.locator('input[type="checkbox"]')
    await expect(boxes.nth(0)).not.toBeChecked()
    await expect(boxes.nth(1)).toBeChecked()

    const username = `e2e-viewer-${suffix}`
    const password = `Viewer-${randomUUID()}-Pw1!`
    const created = await request.post("/api/v1/admin/users", {
      data: { username, password, role: "member" },
    })
    expect(created.status(), await created.text()).toBe(201)
    userId = ((await created.json()) as { id: string }).id
    const member = await request.post(`/api/v1/projects/${projectId}/members`, {
      data: { user_id: userId, role: "viewer" },
    })
    expect(member.status(), await member.text()).toBe(201)

    const viewerContext = await browser.newContext({
      baseURL: new URL(page.url()).origin,
      storageState: { cookies: [], origins: [] },
    })
    try {
      const login = await viewerContext.request.post("/api/v1/auth/login", {
        data: { identifier: username, password },
      })
      expect(login.ok(), await login.text()).toBe(true)
      const viewerPage = await viewerContext.newPage()
      await viewerPage.goto(reportUrl(reportId))
      const viewerBoxes = viewerPage.locator(
        '.report-doc .ProseMirror ul[data-type="taskList"] input[type="checkbox"]',
      )
      await expect(viewerBoxes.nth(0)).not.toBeChecked()
      await expect(viewerBoxes.nth(1)).toBeChecked()
      await viewerBoxes.nth(0).click()
      await expect(viewerBoxes.nth(0)).not.toBeChecked()
      await viewerPage.waitForTimeout(3000)
    } finally {
      await viewerContext.close()
    }

    const saved = await request.get(`/api/v1/reports/${reportId}`)
    expect(saved.status(), await saved.text()).toBe(200)
    expect(((await saved.json()) as { markdown: string }).markdown).toContain("- [ ] todo")
  } finally {
    await request.delete(`/api/v1/projects/${projectId}`)
    if (userId) await request.delete(`/api/v1/admin/users/${userId}`)
  }
})
