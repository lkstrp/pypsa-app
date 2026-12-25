/** The network layer of a map document stays on its coordinates when the map's height changes. */
import { randomUUID } from "node:crypto"
import path from "node:path"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { createNetworkMap } from "../helpers/map"

// The solved network has snapshots, so the time bar appears after the map is built and takes some of its height.
const SOLVED_FIXTURE = path.join(__dirname, "..", "fixtures", "network-solved.nc")

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
]

const WIND = [70, 130, 180]
const GAS = [184, 134, 11]

/** The legend repeats the marker colours at the left edge of the map. */
const LEGEND_WIDTH = 220

test.setTimeout(3 * 60_000)

/** Count the pixels of one carrier colour on the map, with their mean height relative to the map's centre. */
async function marker(page: Page, colour: number[]): Promise<{ count: number; offset: number }> {
  const box = (await page.locator("canvas.maplibregl-canvas").boundingBox())!
  const clip = { ...box, x: box.x + LEGEND_WIDTH, width: box.width - LEGEND_WIDTH }
  const png = (await page.screenshot({ clip })).toString("base64")
  return page.evaluate(
    async ({ data, colour }) => {
      const img = new Image()
      img.src = `data:image/png;base64,${data}`
      await img.decode()
      const canvas = document.createElement("canvas")
      canvas.width = img.width
      canvas.height = img.height
      const context = canvas.getContext("2d")!
      context.drawImage(img, 0, 0)
      const rgba = context.getImageData(0, 0, canvas.width, canvas.height).data
      let count = 0
      let sum = 0
      for (let i = 0; i < rgba.length; i += 4) {
        if (colour.every((value, channel) => Math.abs(rgba[i + channel] - value) < 6)) {
          count++
          sum += Math.floor(i / 4 / canvas.width)
        }
      }
      return { count, offset: sum / count - canvas.height / 2 }
    },
    { data: png, colour },
  )
}

/** Wait until the map has taken its new size and drawn it. */
async function settle(page: Page) {
  // The map still reads as idle until the resize reaches it.
  await page.waitForTimeout(500)
  await expect(page.locator('[data-map-idle="true"]')).toBeVisible({ timeout: 45_000 })
  await page.waitForTimeout(1500)
}

for (const viewport of VIEWPORTS) {
  const size = `${viewport.width}x${viewport.height}`

  test(`bus markers keep their place when the map height changes at ${size}`, async ({
    page,
    request,
  }) => {
    const suffix = randomUUID().slice(0, 8)
    const project = await request.post("/api/v1/projects/", {
      data: { name: `e2e-map-resize-${suffix}` },
    })
    expect(project.status(), await project.text()).toBe(201)
    const { id: projectId } = (await project.json()) as { id: string }
    const network = await importFixtureNetwork(
      request,
      projectId,
      `e2e-map-resize-net-${suffix}`,
      SOLVED_FIXTURE,
    )
    const mapId = await createNetworkMap(request, projectId, network.path, `resize-${suffix}`)

    await page.addInitScript(() => {
      window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
    })
    await page.setViewportSize(viewport)
    await page.goto(`/projects/${projectId}/maps/${mapId}`)
    await expect(page.getByText("Wind", { exact: true })).toBeVisible({ timeout: 45_000 })
    await settle(page)

    const wind = await marker(page, WIND)
    expect.soft(wind.count, "Wind marker pixels in the first view").toBeGreaterThan(200)
    const before = await marker(page, GAS)
    expect(before.count, "Gas marker pixels in the first view").toBeGreaterThan(200)

    await page.setViewportSize({ width: viewport.width, height: viewport.height - 100 })
    await settle(page)

    // The map keeps its centre on a resize, so a marker keeps its distance to it.
    const after = await marker(page, GAS)
    expect(after.count, "Gas marker pixels after the resize").toBeGreaterThan(200)
    expect(Math.abs(after.offset - before.offset), "shift of the gas marker").toBeLessThan(3)
  })
}
