/**
 * The file host's HTML network policy against real library output.
 *
 * Each committed `fixtures/rich/*.html` (folium, pydeck, Plotly, Bokeh in their CDN modes)
 * is uploaded into a fresh project, minted `as=inline` and framed inside an app page. The
 * page has to draw, no `securitypolicyviolation` may fire in any frame, and the same URL
 * opened as a top-level navigation has to download rather than render.
 * `tests/backend/filehost/test_fixture_hosts.py` is the offline twin that checks the
 * hosts these files load from against the default allow-lists.
 */
import { randomUUID } from "node:crypto"
import { readFileSync } from "node:fs"
import path from "node:path"
import { expect, test, type FrameLocator, type Page } from "@playwright/test"

import { cloneFixtureWorkflow, followFileRedirect, uploadWorkdirFile } from "../helpers/api"

const RICH = path.join(__dirname, "..", "fixtures", "rich")

interface Fixture {
  name: string
  /** What proves the page drew, looked up inside the frame. */
  marker: (frame: FrameLocator) => ReturnType<FrameLocator["locator"]>
  /** Plotly pages also get the modebar's PNG export. */
  plotly?: boolean
}

const FIXTURES: Fixture[] = [
  { name: "folium_map", marker: (f) => f.locator("img.leaflet-tile-loaded").first() },
  { name: "pydeck_map", marker: (f) => f.locator("canvas").first() },
  {
    name: "plotly_maplibre",
    marker: (f) => f.locator("canvas.maplibregl-canvas").first(),
    plotly: true,
  },
  { name: "plotly_geo", marker: (f) => f.locator(".main-svg").first(), plotly: true },
  { name: "plotly_scattergl", marker: (f) => f.locator("canvas.gl-canvas").first(), plotly: true },
  { name: "bokeh_customjs", marker: (f) => f.locator(".bk-Canvas").first() },
]

/** Report violations from every frame, the file host's included, through one exposed function. */
async function collectViolations(page: Page): Promise<string[]> {
  const violations: string[] = []
  await page.exposeFunction("__reportCsp", (message: string) => violations.push(message))
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (event) => {
      const report = (window as unknown as { __reportCsp?: (m: string) => void }).__reportCsp
      report?.(`${event.violatedDirective} blocked ${event.blockedURI}`)
    })
  })
  page.on("console", (message) => {
    if (message.type() === "error" && /content security policy/i.test(message.text())) {
      violations.push(message.text())
    }
  })
  return violations
}

for (const fixture of FIXTURES) {
  test(`${fixture.name} renders under the HTML network policy`, async ({
    page,
    request,
    context,
  }) => {
    const suffix = randomUUID().slice(0, 8)
    const project = await request.post("/api/v1/projects/", {
      data: { name: `e2e-html-${suffix}` },
    })
    expect(project.status(), await project.text()).toBe(201)
    const { id: projectId } = (await project.json()) as { id: string }
    await cloneFixtureWorkflow(request, projectId)

    const workdirPath = `rich/${fixture.name}.html`
    await uploadWorkdirFile(
      request,
      projectId,
      workdirPath,
      readFileSync(path.join(RICH, `${fixture.name}.html`)),
      "text/html",
    )
    const url = await followFileRedirect(request, projectId, workdirPath, "inline")

    const violations = await collectViolations(page)
    await page.goto("/")
    await page.evaluate((src) => {
      const frame = document.createElement("iframe")
      frame.id = "rich-output"
      frame.src = src
      frame.style.cssText =
        "position:fixed;inset:0;width:100vw;height:100vh;border:0;background:#fff"
      document.body.appendChild(frame)
    }, url)
    const frame = page.frameLocator("#rich-output")

    const marker = fixture.marker(frame)
    await expect(marker).toBeAttached({ timeout: 20_000 })
    // A canvas or tile that is attached but zero-sized has not drawn.
    await expect
      .poll(async () => (await marker.boundingBox())?.width ?? 0, { timeout: 20_000 })
      .toBeGreaterThan(0)

    if (fixture.plotly) {
      await frame.locator(".js-plotly-plot").first().hover()
      const png = frame.locator('.modebar-btn[data-title="Download plot as a PNG"]')
      const [download] = await Promise.all([page.waitForEvent("download"), png.click()])
      expect(download.suggestedFilename()).toMatch(/\.png$/)
    }

    expect(violations, "CSP violations").toEqual([])

    // The same URL as a top-level navigation must not render as a page.
    const tab = await context.newPage()
    const [download] = await Promise.all([
      tab.waitForEvent("download"),
      // A navigation that turns into a download rejects with ERR_ABORTED.
      tab.goto(url).catch(() => undefined),
    ])
    expect(download.url()).toContain(new URL(url).host)
    await tab.close()
  })
}
