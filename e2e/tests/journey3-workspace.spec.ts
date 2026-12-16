/** Journey 3: panes, split by drag, URL write on drag end, link reopen in a second browser, undo, and legacy link normalising. */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

const hashOf = (page: Page) => new URL(page.url()).hash

/** The ordered pills of every pane, by `kind:id`, as the stage renders them. */
async function panes(page: Page): Promise<string[][]> {
  return page.locator("[data-pane]").evaluateAll((els) =>
    els.map((el) =>
      Array.from(el.querySelectorAll("[data-pill]"))
        .filter((pill) => pill.getAttribute("aria-hidden") !== "true")
        .map((pill) => pill.getAttribute("data-pill") ?? ""),
    ),
  )
}

test("panes: split, resize, share, undo and an old link", async ({ page, browser, request }) => {
  const suffix = randomUUID().slice(0, 8)
  const projectName = `e2e-workspace-${suffix}`
  const networkStem = `e2e-network-${suffix}`
  const mapName = `e2e-map-${suffix}`

  const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const network = await importFixtureNetwork(request, projectId, networkStem)
  const map = await request.post("/api/v1/maps/", {
    data: { project_id: projectId, name: mapName },
  })
  expect(map.status(), await map.text()).toBeLessThan(300)

  await page.goto(`/projects/${projectId}`)
  const sidebar = page.locator('[data-slot="sidebar-inner"]')

  // maplibre swallows a 404 on its runtime-resolved worker, so a build missing it only shows as a blank basemap.
  const workerScript = page.waitForResponse(
    (response) => response.url().includes("maplibre-gl-worker") && response.ok(),
  )

  // Pills carry the kind id, not the URL token.
  await sidebar.getByRole("button", { name: network.name }).click()
  await expect(page.locator('[data-pill^="network:"]')).toBeVisible()
  await sidebar.getByRole("button", { name: mapName }).click()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()
  expect((await workerScript).headers()["content-type"]).toContain("text/javascript")
  await expect(page.locator("[data-pane]")).toHaveCount(1)
  await expect.poll(() => hashOf(page)).toMatch(/^#v1\//)

  // Drag the map pill onto the right edge of the pane body to split it.
  // pragmatic-drag-and-drop needs real pointer input, so the drag is stepped by hand.
  const pill = page.locator('[data-pill^="map:"]')
  const body = page.locator("[data-pane-drop]")
  const from = (await pill.boundingBox())!
  const to = (await body.boundingBox())!
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(to.x + to.width / 2, to.y + to.height / 2, { steps: 10 })
  await page.mouse.move(to.x + to.width * 0.95, to.y + to.height / 2, { steps: 10 })
  await expect(page.locator('[data-drop-region="right"]')).toBeVisible()
  await page.mouse.up()

  await expect(page.locator("[data-pane]")).toHaveCount(2)
  await expect.poll(async () => (await panes(page)).map((p) => p.length)).toEqual([1, 1])
  await expect.poll(() => hashOf(page)).toMatch(/^#v1\/h\(/)
  const split = hashOf(page)

  // Resize: the address holds still while the handle is held, and follows once released.
  const handle = page.locator("[data-gap]")
  const bar = (await handle.boundingBox())!
  const x = bar.x + bar.width / 2
  const y = bar.y + bar.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + 120, y, { steps: 10 })
  await page.waitForTimeout(300)
  expect(hashOf(page)).toBe(split)
  await page.mouse.up()
  await expect.poll(() => hashOf(page)).not.toBe(split)
  const resized = hashOf(page)
  const layout = await panes(page)

  // The same address in a second browser (no storage carried over) shows the same panes and tabs.
  const state = await page.context().storageState()
  const second = await browser.newContext({ storageState: { cookies: state.cookies, origins: [] } })
  try {
    const other = await second.newPage()
    await other.goto(page.url())
    await expect.poll(() => panes(other)).toEqual(layout)
    expect(hashOf(other)).toBe(resized)
  } finally {
    await second.close()
  }

  // Cmd+Z returns the layout from before the resize. No text field has focus.
  // A click on the stage's corner would land on the sidebar rail, which overlaps it.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect.poll(() => hashOf(page)).toBe(split)
  expect(await panes(page)).toEqual(layout)

  // An old single-entity link opens that surface and normalises to the layout form.
  await page.goto(`/projects/${projectId}/networks/${network.path}`)
  await expect.poll(() => hashOf(page)).toMatch(/^#v1\//)
  await expect(page.locator('[data-pill^="network:"]')).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}#v1/`))
})
