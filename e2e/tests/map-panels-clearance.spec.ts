/** The Layers drawer floating over a narrow map leaves its own toggle clickable above the time strip. */
import { randomUUID } from "node:crypto"
import path from "node:path"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { createNetworkMap } from "../helpers/map"

// Only a solved network varies in time, which is what brings up the time strip.
const SOLVED = path.join(__dirname, "..", "fixtures", "network-solved.nc")

// At 1280 the drawer docks beside the map until the Explorer narrows the pane.
const VIEWPORTS = [
  { width: 390, height: 844, explorer: false },
  { width: 1280, height: 800, explorer: true },
]

// One page load per viewport, and each may wait 45s for the network.
test.setTimeout(3 * 60_000)

test("a second click on Layers closes the drawer above the time strip", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-map-panels-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(
    request,
    projectId,
    `e2e-map-panels-net-${suffix}`,
    SOLVED,
  )
  const mapId = await createNetworkMap(request, projectId, network.path, `e2e map panels ${suffix}`)

  for (const { width, height, explorer } of VIEWPORTS) {
    await test.step(`${width}x${height}`, async () => {
      await page.setViewportSize({ width, height })
      await page.goto(`/projects/${projectId}/maps/${mapId}`)
      await expect(page.locator('[data-slot="time-track"]')).toBeVisible({ timeout: 45_000 })
      if (explorer) await page.getByRole("button", { name: "Explorer", exact: true }).click()

      const toggle = page.getByRole("button", { name: "Layers", exact: true })
      const drawer = page.locator('[data-slot="layers-drawer"]')
      await toggle.click()
      await expect(drawer).toBeVisible()
      await expect(drawer).toHaveCSS("position", "absolute")
      await toggle.click({ timeout: 5_000 })
      await expect(drawer).toBeHidden()
    })
  }
})
