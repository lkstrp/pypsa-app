/** Map scene: a `geometry` choropleth input layer, with the container and readiness signal of `network-map.spec.ts`. */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test } from "@playwright/test"

import { cloneFixtureWorkflow } from "../helpers/api"

const STYLE_PATH = path.join(__dirname, "map.css")
const REGIONS = path.join(__dirname, "..", "fixtures", "regions.geojson")
const REGIONS_PATH = "inputs/regions.geojson"

// The workflow clone dwarfs the 60s default from playwright.config.ts.
test.setTimeout(4 * 60_000)

test("an input layer draws a choropleth of the uploaded regions", async ({ page, request }) => {
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-input-map-${randomUUID().slice(0, 8)}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  await cloneFixtureWorkflow(request, projectId)

  const upload = await request.post(`/api/v1/projects/${projectId}/workdir/files`, {
    multipart: {
      path: REGIONS_PATH,
      file: {
        name: "regions.geojson",
        mimeType: "application/geo+json",
        buffer: readFileSync(REGIONS),
      },
    },
  })
  expect(upload.status(), await upload.text()).toBe(201)

  const created = await request.post("/api/v1/maps/", {
    data: {
      project_id: projectId,
      name: "Regional demand",
      spec: {
        version: 1,
        layers: [
          {
            id: "regions",
            type: "geometry",
            name: "Regional demand",
            source: { kind: "file", path: REGIONS_PATH },
            params: { form: "choropleth", query: { value: "demand", unit: "MW" } },
          },
        ],
      },
    },
  })
  expect(created.status(), await created.text()).toBe(201)
  const { id: mapId } = (await created.json()) as { id: string }

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })

  // The map idles on the empty basemap before the layer arrives, so wait for its render first.
  const rendered = page.waitForResponse(
    (r) => r.url().endsWith("/api/v1/maps/layers/render") && r.request().method() === "POST",
    { timeout: 60_000 },
  )
  await page.goto(`/projects/${projectId}/maps/${mapId}`)
  const render = await rendered
  expect(render.status(), await render.text()).toBe(200)
  expect(((await render.json()) as { state: string }).state).toBe("ready")
  const mapRoot = page.locator('[data-map-idle="true"]')
  await expect(mapRoot).toBeVisible({ timeout: 45_000 })

  await page.mouse.move(0, 0)
  await expect(mapRoot).toHaveScreenshot("input-layer-map.png", { stylePath: STYLE_PATH })
})
