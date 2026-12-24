/** The opening fit of the network map leaves the floating toolbar clear of bus markers. */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
  { width: 900, height: 700 },
  { width: 390, height: 844 },
]

// One page load per viewport, and each may wait 45s for the network.
test.setTimeout(4 * 60_000)

type Clip = { x: number; y: number; width: number; height: number }

/** Count the strongly coloured pixels in `clip`, which are bus markers since the ground and the chrome are grey. */
async function markerPixels(page: Page, clip: Clip): Promise<number> {
  const png = (await page.screenshot({ clip })).toString("base64")
  return page.evaluate(async (data) => {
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
    for (let i = 0; i < rgba.length; i += 4) {
      const [r, g, b] = rgba.subarray(i, i + 3)
      if (Math.max(r, g, b) - Math.min(r, g, b) > 90) count++
    }
    return count
  }, png)
}

test("the network map opens with no bus marker under its toolbar", async ({ page, request }) => {
  const suffix = randomUUID().slice(0, 8)

  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-map-toolbar-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `e2e-map-toolbar-net-${suffix}`)

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
  })

  for (const viewport of VIEWPORTS) {
    const size = `${viewport.width}x${viewport.height}`
    await page.setViewportSize(viewport)
    await page.goto(`/projects/${projectId}/networks/${network.path}?section=map`)
    // The map mounts before the network loads, so idle alone can match an empty map.
    await expect(page.getByText("Installed Capacity", { exact: true })).toBeVisible({
      timeout: 45_000,
    })
    const mapRoot = page.locator('[data-map-idle="true"]')
    await expect(mapRoot).toBeVisible({ timeout: 45_000 })

    const pill = page
      .locator("div.absolute.bottom-4")
      .filter({ has: page.getByRole("button", { name: "Layers", exact: true }) })
    const pillBox = await pill.boundingBox()
    const mapBox = await mapRoot.boundingBox()
    expect(pillBox, size).not.toBeNull()
    expect(mapBox, size).not.toBeNull()
    await pill.evaluate((el) => {
      el.style.visibility = "hidden"
    })

    expect.soft(await markerPixels(page, pillBox!), `under the toolbar at ${size}`).toBe(0)
    expect(await markerPixels(page, mapBox!), `on the map at ${size}`).toBeGreaterThan(500)
  }
})
