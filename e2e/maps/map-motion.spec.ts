/**
 * Map scene: the network layer's fade ends on the same picture a snap draws.
 *
 * The maps project defaults to reduced motion, so this file opts out of it. One page makes the
 * change with motion allowed and waits out the fade, a second page makes the same change under
 * reduced motion, and the two end states are compared. Neither needs a committed baseline.
 * Runs in the pinned container of `make test-e2e-maps`.
 */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { createNetworkMap, growGlyphs, openNetworkMap } from "../helpers/map"

const STYLE = readFileSync(path.join(__dirname, "map.css"), "utf8")
// The fade lasts 700 ms. The margin covers a slow software-rendered frame.
const FADE_MS = 700 + 800

test.use({ reducedMotion: "no-preference" })
// The import and two map loads, one after the other, outgrow the 60s default from playwright.config.ts.
test.setTimeout(6 * 60_000)

/**
 * The share of pixels that differ between two shots, decoded in the browser so the spec needs no
 * image library.
 */
async function differing(page: Page, a: Buffer, b: Buffer): Promise<number> {
  return page.evaluate(
    async ([x, y]) => {
      const load = async (b64: string) => {
        const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))
        const bitmap = await createImageBitmap(new Blob([bytes], { type: "image/png" }))
        const canvas = new OffscreenCanvas(bitmap.width, bitmap.height)
        const ctx = canvas.getContext("2d")!
        ctx.drawImage(bitmap, 0, 0)
        return ctx.getImageData(0, 0, bitmap.width, bitmap.height)
      }
      const [p, q] = await Promise.all([load(x), load(y)])
      if (p.width !== q.width || p.height !== q.height) return Number.POSITIVE_INFINITY
      let count = 0
      for (let i = 0; i < p.data.length; i += 4) {
        const d =
          Math.abs(p.data[i] - q.data[i]) +
          Math.abs(p.data[i + 1] - q.data[i + 1]) +
          Math.abs(p.data[i + 2] - q.data[i + 2])
        if (d > 24) count++
      }
      return count / (p.width * p.height)
    },
    [a.toString("base64"), b.toString("base64")],
  )
}

async function shot(page: Page): Promise<Buffer> {
  return page.locator('[data-map-idle="true"]').screenshot({ style: STYLE })
}

test("the map's end state after a fade matches a snap", async ({ page, context, request }) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-motion-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `e2e-motion-network-${suffix}`)
  const fadedId = await createNetworkMap(
    request,
    projectId,
    network.path,
    `e2e-motion-fade-${suffix}`,
  )
  const snapId = await createNetworkMap(
    request,
    projectId,
    network.path,
    `e2e-motion-snap-${suffix}`,
  )

  const faded = page
  const snapped = await context.newPage()
  await snapped.emulateMedia({ reducedMotion: "reduce" })
  // Guards the premise: the faded page really runs with motion allowed, the snapped one without.
  expect(await faded.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(
    false,
  )
  expect(await snapped.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches)).toBe(
    true,
  )

  await openNetworkMap(faded, projectId, fadedId)
  await openNetworkMap(snapped, projectId, snapId)
  const before = await shot(faded)
  await growGlyphs(faded, FADE_MS)
  await growGlyphs(snapped)

  const [a, b] = [await shot(faded), await shot(snapped)]
  await test.info().attach("before.png", { body: before, contentType: "image/png" })
  await test.info().attach("faded.png", { body: a, contentType: "image/png" })
  await test.info().attach("snapped.png", { body: b, contentType: "image/png" })

  // The glyphs really grew, so the match below is not two empty or untouched maps. The fixture is
  // small, so the floor sits just above the match's own tolerance.
  expect(await differing(faded, before, a)).toBeGreaterThan(0.002)
  // A few antialiased edges may differ.
  expect(await differing(faded, a, b)).toBeLessThan(0.002)
})
