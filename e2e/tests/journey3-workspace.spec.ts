/** Journey 3: Project from the palette, an edge drop opening a group, a run in a new group, resize, link reopen, undo, legacy link. */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import { cloneFixtureWorkflow, importFixtureNetwork } from "../helpers/api"

// Three groups need a viewport of 1440 px or more, the default 1280 caps the stage at two.
test.use({ viewport: { width: 1600, height: 900 } })

const hashOf = (page: Page) => new URL(page.url()).hash

/** The ordered pills of every group, by `kind:id`. */
async function panes(page: Page): Promise<string[][]> {
  return page.locator("[data-group-id]").evaluateAll((els) =>
    els.map((el) =>
      Array.from(el.querySelectorAll("[data-pill]"))
        .filter((pill) => pill.getAttribute("aria-hidden") !== "true")
        .map((pill) => pill.getAttribute("data-pill") ?? ""),
    ),
  )
}

test("groups: edge drop, resize, share, undo and an old link", async ({
  page,
  browser,
  request,
}) => {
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

  await cloneFixtureWorkflow(request, projectId)
  const backends = await request.get("/api/v1/runs/backends")
  const local = ((await backends.json()) as { id: string; name: string }[]).find(
    (b) => b.name === "local",
  )
  expect(local).toBeTruthy()
  const run = await request.post("/api/v1/runs/", {
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    data: { project_id: projectId, configfile: "config/config.yaml", backend_id: local!.id },
  })
  expect(run.ok(), await run.text()).toBeTruthy()

  await page.goto(`/projects/${projectId}`)

  // maplibre swallows a 404 on its runtime-resolved worker, so a build missing it only shows as a blank basemap.
  const workerScript = page.waitForResponse(
    (response) => response.url().includes("maplibre-gl-worker") && response.ok(),
  )

  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands…").fill("Open Project")
  await page.getByRole("option", { name: "Open Project" }).click()
  const library = page.locator('[data-pill^="library:"]')
  await expect(library).toBeVisible()
  // Pills carry the kind id, not the URL token.
  await page.getByRole("button", { name: network.name }).click()
  await expect(page.locator('[data-pill^="network:"]')).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await expect.poll(() => hashOf(page)).toMatch(/^#v2\//)

  // Drag the map row onto the right edge.
  // pragmatic-drag-and-drop needs real pointer input, so the drag is stepped by hand.
  await library.click()
  const row = page.getByRole("button", { name: mapName })
  const stage = (await page.locator("[data-stage]").boundingBox())!
  const from = (await row.boundingBox())!
  await page.mouse.move(from.x + from.width / 2, from.y + from.height / 2)
  await page.mouse.down()
  await page.mouse.move(from.x + from.width / 2 + 20, from.y + from.height / 2, { steps: 5 })
  await page.mouse.move(stage.x + stage.width / 2, stage.y + stage.height / 2, { steps: 10 })
  await page.mouse.move(stage.x + stage.width - 12, stage.y + stage.height / 2, { steps: 10 })
  await expect(page.locator('[data-workspace-edge="right"]')).toBeVisible()
  await page.mouse.up()

  await expect(page.locator("[data-group-id]")).toHaveCount(2)
  await expect.poll(async () => (await panes(page)).map((p) => p.length)).toEqual([2, 1])
  await expect.poll(() => hashOf(page)).toMatch(/^#v2\/[^,]+,/)
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()
  expect((await workerScript).headers()["content-type"]).toContain("text/javascript")

  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands…").fill("config.yaml")
  await expect(page.getByRole("option", { name: /config\.yaml/ })).toBeVisible()
  await page.keyboard.press("ControlOrMeta+Enter")
  await expect(page.locator('[data-pill^="run:"]')).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(3)

  const split = hashOf(page)

  // Resize: the address holds still while the handle is held, and follows once released.
  const handle = page
    .locator("[data-group-id]")
    .first()
    .locator('xpath=ancestor::*[@data-panel][1]/following-sibling::*[@role="separator"][1]')
  const bar = (await handle.boundingBox())!
  const x = bar.x + bar.width / 2
  const y = bar.y + bar.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x - 120, y, { steps: 10 })
  await page.waitForTimeout(300)
  expect(hashOf(page)).toBe(split)
  await page.mouse.up()
  await expect.poll(() => hashOf(page)).not.toBe(split)
  const resized = hashOf(page)
  const layout = await panes(page)

  // A second browser with no storage.
  const state = await page.context().storageState()
  const second = await browser.newContext({
    storageState: { cookies: state.cookies, origins: [] },
  })
  try {
    const other = await second.newPage()
    await other.goto(page.url())
    await expect.poll(() => panes(other)).toEqual(layout)
    expect(hashOf(other)).toBe(resized)
  } finally {
    await second.close()
  }

  // Cmd+Z returns the layout from before the resize. No text field has focus.
  // A click on the stage's corner would land on a surface.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect.poll(() => hashOf(page)).toBe(split)
  expect(await panes(page)).toEqual(layout)

  // An old single-entity link opens that surface and normalises to the layout form.
  await page.goto(`/projects/${projectId}/networks/${network.path}`)
  await expect.poll(() => hashOf(page)).toMatch(/^#v2\//)
  await expect(page.locator('[data-pill^="network:"]')).toBeVisible()
  await expect(page).toHaveURL(new RegExp(`/projects/${projectId}#v2/`))
})
