/** Journey 7: Mod+Backslash opens Project as a narrow left group, closing its tab folds back. */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

// Wide enough for two groups.
test.use({ viewport: { width: 1600, height: 900 } })

/** The ordered pills of every group, by `kind:id`. */
async function groups(page: Page): Promise<string[][]> {
  return page.locator("[data-group-id]").evaluateAll((els) =>
    els.map((el) =>
      Array.from(el.querySelectorAll("[data-pill]"))
        .filter((pill) => pill.getAttribute("aria-hidden") !== "true")
        .map((pill) => pill.getAttribute("data-pill") ?? ""),
    ),
  )
}

test("mod+backslash opens Project on the left, closing it leaves one group", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-groups-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const report = await request.post("/api/v1/reports/", {
    data: { name: `e2e-report-${suffix}`, project_id: projectId, markdown: `Groups ${suffix}.` },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  await page.goto(`/projects/${projectId}/reports/${reportId}`)
  await expect(page.locator('[data-pill^="report:"]')).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)

  // No text field has focus, so the shortcut reaches the workspace.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+Backslash")

  await expect(page.locator("[data-group-id]")).toHaveCount(2)
  await expect
    .poll(async () => (await groups(page)).map((g) => g[0]?.split(":")[0]))
    .toEqual(["library", "report"])

  const [left, right] = await page
    .locator("[data-group-id]")
    .evaluateAll((els) => els.map((el) => el.getBoundingClientRect().width))
  expect(left).toBeGreaterThan(200)
  expect(left).toBeLessThan(right)

  await page.locator('[data-pill^="library:"]').click({ button: "right" })
  await page.getByRole("menuitem", { name: "Close", exact: true }).click()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await expect(page.locator('[data-pill^="library:"]')).toHaveCount(0)
  await expect(page.locator('[data-pill^="report:"]')).toBeVisible()
})

/** Drags a tab pill onto the right edge with stepped pointer input, which pragmatic-drag-and-drop needs. */
async function dragPillToRightEdge(page: Page, pill: string) {
  const stage = (await page.locator("[data-stage]").boundingBox())!
  const from = (await page.locator(`[data-pill="${pill}"]`).boundingBox())!
  const y = stage.y + stage.height / 2
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(from.x + from.width / 2 + 20, from.y + from.height / 2, { steps: 5 })
  await page.mouse.move(stage.x + stage.width / 2, y, { steps: 10 })
  await page.mouse.move(stage.x + stage.width - 12, y, { steps: 10 })
}

test("edge drops open up to three groups, a narrow window folds to two, an old link opens as groups", async ({
  page,
  request,
}) => {
  await page.setViewportSize({ width: 1920, height: 1000 })
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-groups-cap-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const ids: string[] = []
  for (const n of ["a", "b", "c", "d"]) {
    const report = await request.post("/api/v1/reports/", {
      data: { name: `e2e-${n}-${suffix}`, project_id: projectId, markdown: `Report ${n}.` },
    })
    expect(report.status(), await report.text()).toBe(201)
    ids.push(((await report.json()) as { id: string }).id)
  }
  const [a, b, c, d] = ids

  // One group with four tabs, each right-edge drop moves the last tab out.
  await page.goto(`/projects/${projectId}#v2/report.${a}~report.${b}~report.${c}~report.${d}`)
  await expect(page.locator("[data-group-id]")).toHaveCount(1)

  await dragPillToRightEdge(page, `report:${d}`)
  await expect(page.locator('[data-workspace-edge="right"]')).toBeVisible()
  await page.mouse.up()
  await expect(page.locator("[data-group-id]")).toHaveCount(2)

  await dragPillToRightEdge(page, `report:${c}`)
  await expect(page.locator('[data-workspace-edge="right"]')).toBeVisible()
  await page.mouse.up()
  await expect(page.locator("[data-group-id]")).toHaveCount(3)

  // At the cap the edge zones do not appear, and the drop changes nothing.
  await dragPillToRightEdge(page, `report:${b}`)
  await page.waitForTimeout(300)
  await expect(page.locator("[data-workspace-edge]")).toHaveCount(0)
  await page.mouse.up()
  await expect(page.locator("[data-group-id]")).toHaveCount(3)

  // Below 1440 px the stage folds to two groups.
  await page.setViewportSize({ width: 1300, height: 1000 })
  await expect(page.locator("[data-group-id]")).toHaveCount(2)

  // An old #v1 link h(a, v(b, c)) opens as two groups, [a] and [b, c].
  await page.setViewportSize({ width: 1920, height: 1000 })
  await page.goto("about:blank")
  await page.goto(`/projects/${projectId}#v1/h(report.${a},v(report.${b},report.${c}))`)
  await expect(page.locator("[data-group-id]")).toHaveCount(2)
  await expect
    .poll(async () => await groups(page))
    .toEqual([[`report:${a}`], [`report:${b}`, `report:${c}`]])
})
