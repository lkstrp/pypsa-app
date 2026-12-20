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
import { stubAssistantReply } from "../helpers/assistant"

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

  // Held until the map is open, so the turn settles onto a stage with something to rearrange.
  const release = await stubAssistantReply(page, {
    projectId,
    name: "Layout journey session",
    prompt: "Show the network next to the map",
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
  })

  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands…").fill("Library")
  await page.getByRole("option", { name: "Library" }).click()
  await page.getByRole("button", { name: mapName }).click()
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
