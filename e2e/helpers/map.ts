/** The steps the map specs share: a map of one network, opened with its layer's properties. */
import { expect, type APIRequestContext, type Page } from "@playwright/test"

import { createDocument } from "./api"

/** Saves a map of one network layer and returns its id. */
export async function createNetworkMap(
  request: APIRequestContext,
  projectId: string,
  networkPath: string,
  name: string,
): Promise<string> {
  return createDocument(request, projectId, "map", name, {
    version: 1,
    layers: [
      {
        id: "network",
        type: "network",
        name: "Network",
        source: { kind: "network", path: networkPath },
        params: {},
        visible: true,
      },
    ],
  })
}

/** Opens the map and its layer's properties, with the bus glyphs drawn at their first size. */
export async function openNetworkMap(page: Page, projectId: string, mapId: string) {
  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
  })
  await page.goto(`/projects/${projectId}/maps/${mapId}`)
  const mapRoot = page.locator('[data-map-idle="true"]')
  await expect(mapRoot).toBeVisible({ timeout: 60_000 })
  await page.getByRole("button", { name: "Layers", exact: true }).click()
  await page.getByRole("region", { name: "Layers" }).locator("li [role=button]").first().click()
  // Selecting a layer does not open its properties.
  await page.getByRole("button", { name: "Show properties" }).click()
  await expect(page.getByRole("complementary", { name: "Layer properties" })).toBeVisible()
  // The map also idles without data, only a loaded network fills the selected layer's legend.
  await expect(
    page.locator("[data-map-chrome]").getByText("Installed Capacity", { exact: true }),
  ).toBeVisible({ timeout: 45_000 })
  // The first fit runs when the network loads, before or after the panels narrowed the map, so frame it again.
  await page.getByRole("button", { name: "Fit", exact: true }).click()
  // The glyphs rebuild for the new zoom a frame later, which is when the map stops being idle.
  await page.evaluate(
    () => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))),
  )
  await expect(mapRoot).toBeVisible({ timeout: 45_000 })
  await page.mouse.move(0, 0)
}

/** Grows the bus glyphs, which resizes every pie, and waits `settleMs` for a fade and then for the map to idle. */
export async function growGlyphs(page: Page, settleMs = 0) {
  const slider = page.getByRole("group", { name: "Glyph scale" }).getByRole("slider")
  await slider.focus()
  for (let i = 0; i < 12; i++) await slider.press("ArrowRight")
  if (settleMs) await page.waitForTimeout(settleMs)
  await expect(page.locator('[data-map-idle="true"]')).toBeVisible({ timeout: 45_000 })
  await page.mouse.move(0, 0)
}
