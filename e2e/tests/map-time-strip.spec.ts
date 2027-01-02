/** The map's time strip over one year: what is drawn is what the pointer hits, and keyed steps are saved once. */
import { randomUUID } from "node:crypto"
import path from "node:path"
import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { createNetworkMap } from "../helpers/map"
import { openPalette } from "../helpers/shell"

const YEAR = path.join(__dirname, "..", "fixtures", "network-year.nc")

test.setTimeout(2 * 60_000)

/** Opens a map of the one-year network on the step Month and returns its strip, slider and map name. */
async function openMonths(page: Page, request: APIRequestContext) {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-time-strip-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(
    request,
    projectId,
    `e2e-time-strip-net-${suffix}`,
    YEAR,
  )
  const name = `e2e time strip ${suffix}`
  const mapId = await createNetworkMap(request, projectId, network.path, name)

  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-basemap", '{"state":{"basemap":"none"},"version":0}')
  })
  await page.goto(`/projects/${projectId}/maps/${mapId}`)
  const strip = page.locator('[data-slot="time-strip"]')
  await expect(strip).toBeVisible({ timeout: 45_000 })
  await strip.getByRole("button", { name: "Month", exact: true }).click()
  const slider = strip.getByRole("slider", { name: "Time" })
  await expect(strip.getByText("1 / 12", { exact: true })).toBeVisible()
  return { strip, slider, name }
}

/** The centre of the drawn dot. */
async function dotCentre(strip: Locator) {
  const box = await strip.locator('[data-slot="slider-thumb"]').boundingBox()
  if (!box) throw new Error("the dot is not drawn")
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 }
}

test("a click where a month's dot sits selects that month", async ({ page, request }) => {
  const { strip, slider } = await openMonths(page, request)

  await slider.focus()
  await page.keyboard.press("End")
  await expect(strip.getByText("Dec 2030", { exact: true })).toBeVisible()
  await expect(strip.getByText("12 / 12", { exact: true })).toBeVisible()
  const december = await dotCentre(strip)
  await page.keyboard.press("Home")
  await expect(strip.getByText("Jan 2030", { exact: true })).toBeVisible()
  await page.mouse.click(december.x, december.y)
  await expect(strip.getByText("Dec 2030", { exact: true })).toBeVisible()

  await page.keyboard.press("Home")
  for (let i = 0; i < 6; i++) await page.keyboard.press("ArrowRight")
  await expect(strip.getByText("Jul 2030", { exact: true })).toBeVisible()
  const july = await dotCentre(strip)
  await page.keyboard.press("Home")
  await expect(strip.getByText("Jan 2030", { exact: true })).toBeVisible()
  await page.mouse.click(july.x, july.y)
  await expect(strip.getByText("Jul 2030", { exact: true })).toBeVisible()
})

test("a held arrow key moves at every repeat and saves the time once", async ({
  page,
  request,
}) => {
  // The tab keeps its clock in the user's stored workspace, one write per saved time.
  await page.addInitScript(() => {
    const counted = window as unknown as { timeWrites: number }
    counted.timeWrites = 0
    const timeOf = (stored: string | null) => /"t":"([^"]*)"/.exec(stored ?? "")?.[1]
    const setItem = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith("pypsa-layout:") && timeOf(value) !== timeOf(this.getItem(key)))
        counted.timeWrites++
      setItem.call(this, key, value)
    }
  })
  const timeWrites = () =>
    page.evaluate(() => (window as unknown as { timeWrites: number }).timeWrites)
  const { strip, slider } = await openMonths(page, request)

  await slider.focus()
  await page.keyboard.press("ArrowRight")
  await expect(strip.getByText("2 / 12", { exact: true })).toBeVisible()

  // Past the save delay, so only the held key's writes are counted.
  await page.waitForTimeout(1000)
  const before = await timeWrites()
  // The step Month and the single arrow.
  expect(before).toBe(2)
  for (let i = 0; i < 10; i++) await page.keyboard.down("ArrowRight")
  await page.keyboard.up("ArrowRight")
  await expect(strip.getByText("12 / 12", { exact: true })).toBeVisible()
  await page.waitForTimeout(1000)
  expect(await timeWrites()).toBe(before + 1)
})

test("the next-tab shortcut works from the slider and keeps the time", async ({
  page,
  request,
}) => {
  const { strip, slider, name } = await openMonths(page, request)
  await openPalette(page)
  await page.getByRole("option", { name: "Home", exact: true }).click()
  const home = page.getByRole("tab", { name: "Home" })
  const map = page.getByRole("tab", { name })
  await expect(home).toHaveAttribute("aria-selected", "true")
  await map.click()

  await slider.focus()
  await page.keyboard.press("ArrowRight")
  await expect(strip.getByText("Feb 2030", { exact: true })).toBeVisible()
  await page.keyboard.press("ControlOrMeta+Alt+ArrowRight")
  await expect(home).toHaveAttribute("aria-selected", "true")

  await map.click()
  await expect(strip.getByText("Feb 2030", { exact: true })).toBeVisible()
})
