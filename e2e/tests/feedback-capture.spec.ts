/** Feedback dialog: capturing part of the page over the WebGL network map. */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

// At ratio 1 a capture scaled twice has the right size, so the size check below needs 2.
test.use({ deviceScaleFactor: 2 })

test("capturing the network map attaches a screenshot that is not blank", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)

  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-capture-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `e2e-capture-network-${suffix}`)

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  // The Send feedback entry exists only when the server names a feedback sink.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, feedback_enabled: true } })
  })

  await page.goto(`/projects/${projectId}/networks/${network.path}`)
  await page.getByRole("tab", { name: "Map", exact: true }).click()
  // The map mounts before the network loads, so idle alone can match an empty map.
  await expect(page.getByText("Installed Capacity", { exact: true })).toBeVisible({
    timeout: 45_000,
  })
  const mapRoot = page.locator('[data-map-idle="true"]')
  await expect(mapRoot).toBeVisible({ timeout: 45_000 })
  const box = await mapRoot.boundingBox()
  expect(box).not.toBeNull()
  const { x, y, width, height } = box!

  await page.getByRole("button", { name: "Send feedback" }).click()
  await page.getByRole("button", { name: "Capture part of the page" }).click()

  // 45%-80% of the map on both axes: the line runs through it, clear of the legend and toolbar.
  await page.mouse.move(x + width * 0.45, y + height * 0.45)
  await page.mouse.down()
  await page.mouse.move(x + width * 0.6, y + height * 0.6, { steps: 5 })
  await page.mouse.move(x + width * 0.8, y + height * 0.8, { steps: 5 })
  await page.mouse.up()

  const thumbnail = page.getByRole("dialog").locator("img")
  await expect(thumbnail).toBeVisible({ timeout: 30_000 })
  const src = await thumbnail.getAttribute("src")

  // The image is the selection at device pixels, not scaled twice.
  const dpr = await page.evaluate(() => window.devicePixelRatio)
  const size = await thumbnail.evaluate((img: HTMLImageElement) => [
    img.naturalWidth,
    img.naturalHeight,
  ])
  expect(Math.abs(size[0] - width * 0.35 * dpr)).toBeLessThanOrEqual(2)
  expect(Math.abs(size[1] - height * 0.35 * dpr)).toBeLessThanOrEqual(2)

  // A blank WebGL copy would come back as one uniform colour.
  const distinct = await page.evaluate(async (dataUrl) => {
    const img = new Image()
    img.src = dataUrl
    await img.decode()
    const canvas = document.createElement("canvas")
    canvas.width = img.naturalWidth
    canvas.height = img.naturalHeight
    const ctx = canvas.getContext("2d")!
    ctx.drawImage(img, 0, 0)
    const data = ctx.getImageData(0, 0, canvas.width, canvas.height).data
    const seen = new Set<number>()
    for (let i = 0; i < data.length; i += 4) {
      seen.add(((data[i] << 24) | (data[i + 1] << 16) | (data[i + 2] << 8) | data[i + 3]) >>> 0)
    }
    return seen.size
  }, src!)
  expect(distinct).toBeGreaterThan(1)
})
