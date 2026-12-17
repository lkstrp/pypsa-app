/**
 * Journey 6: a settled assistant turn carrying a layout part puts the network beside the open
 * map, marks the placed tab, lists the change in the reply, undoes in one step, and a reload
 * with the same stream applies nothing again.
 *
 * The stack has no LLM key, so the assistant data is stubbed at the network layer. The session
 * view is a snapshot without the reply, and the stream settles it afterwards: a session this
 * browser has not watched is seeded without applying, so the layout must arrive as a live frame.
 */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

const CHANGE_LINE = "Opened the network beside the map"

/** The ordered pills of every pane, by `kind:id`, as the stage renders them. */
async function panes(page: Page): Promise<string[][]> {
  return page.locator("[data-pane]").evaluateAll((els) =>
    els.map((el) =>
      Array.from(el.querySelectorAll("[data-pill]"))
        .filter((pill) => pill.getAttribute("aria-hidden") !== "true")
        .map((pill) => pill.getAttribute("data-pill") ?? ""),
    ),
  )
}

test("a turn rearranges the stage, undo restores it, a reload applies nothing", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-layout-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const network = await importFixtureNetwork(request, projectId, `e2e-network-${suffix}`)
  const mapName = `e2e-map-${suffix}`
  const created = await request.post("/api/v1/maps/", {
    data: { project_id: projectId, name: mapName },
  })
  expect(created.status(), await created.text()).toBeLessThan(300)
  const { id: mapId } = (await created.json()) as { id: string }

  const sessionId = randomUUID()
  const now = new Date().toISOString()
  const session = {
    id: sessionId,
    name: "Layout journey session",
    model: null,
    project_id: projectId,
    created_at: now,
    updated_at: now,
  }
  const user = {
    id: randomUUID(),
    role: "user",
    parts: { version: 1, parts: [{ type: "text", text: "Show the network next to the map" }] },
    parts_seq: "0",
    active: true,
    status: "complete",
    created_at: now,
    input_tokens: null,
    output_tokens: null,
    cache_read_tokens: null,
    cache_write_tokens: null,
  }
  const reply = {
    ...user,
    id: randomUUID(),
    role: "assistant",
    parts: {
      version: 1,
      parts: [
        {
          type: "layout",
          layout: {
            type: "split",
            dir: "h",
            children: [
              {
                size: 1,
                node: { type: "pane", active: 0, tabs: [{ kind: "network", id: network.path }] },
              },
              {
                size: 1,
                node: {
                  type: "pane",
                  active: 0,
                  tabs: [{ kind: "map", id: mapId }],
                  continues: { kind: "map", id: mapId },
                },
              },
            ],
          },
          adds: null,
          lines: [CHANGE_LINE],
        },
      ],
    },
  }
  const frame = (name: string, id: string, data: object) =>
    `id: ${id}\nevent: ${name}\ndata: ${JSON.stringify(data)}\n\n`

  // The panel only asks for sessions once the version endpoint says the agent is ready.
  await page.route(/\/api\/v1\/version\/$/, async (route) => {
    const response = await route.fetch()
    const body = (await response.json()) as Record<string, unknown>
    await route.fulfill({ response, json: { ...body, agent: "ready" } })
  })
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, (route) =>
    route.fulfill({ json: [session] }),
  )
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}$`), (route) =>
    route.fulfill({ json: { ...session, messages: [user], monitors: [], seq: "1-0" } }),
  )
  // Held until the map is open, so the turn settles onto a stage with something to rearrange.
  let release!: () => void
  const mapOpen = new Promise<void>((resolve) => (release = resolve))
  // The settling frame comes after the snapshot's seq. A long retry keeps the browser from
  // reconnecting when the finite body ends.
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}/stream`), async (route) => {
    await mapOpen
    await route.fulfill({
      status: 200,
      headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
      body: `retry: 600000\n\n${frame("message", "2-0", { event: "message", message: reply })}`,
    })
  })

  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page
    .getByRole("navigation", { name: "Rail" })
    .getByRole("button", { name: "Library" })
    .click()
  const flyout = page.getByRole("complementary", { name: "Library flyout" })
  await flyout.getByRole("button", { name: mapName }).click()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()
  await expect(page.locator("[data-pane]")).toHaveCount(1)
  await page.keyboard.press("Escape")
  const before = await panes(page)
  release()

  // The turn settles, so the network sits beside the map, its tab marked, the change in the reply.
  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await expect(page.locator("[data-pane]")).toHaveCount(2)
  const placed = page.locator('[data-pill^="network:"]')
  await expect(placed.getByRole("img", { name: "Placed by the assistant" })).toBeVisible()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()

  // One Cmd+Z undoes the whole rearrangement. No text field has focus.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect(page.locator("[data-pane]")).toHaveCount(1)
  expect(await panes(page)).toEqual(before)

  // The same stream after a reload, where the record knows the part, so the stage stays as it was.
  await page.reload()
  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await page.waitForTimeout(1000)
  await expect(page.locator("[data-pane]")).toHaveCount(1)
  await expect(page.locator('[data-pill^="network:"]')).toHaveCount(0)
})
