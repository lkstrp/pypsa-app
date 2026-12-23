/**
 * Journey 6: a settled assistant turn carrying a layout part adds the network as a tab of the
 * group that holds the open map (no new group), marks the placed tab, lists the change in the
 * reply, undoes in one step, and a reload with the same stream applies nothing again.
 *
 * The stack has no LLM key, so the assistant data is stubbed at the network layer. The session
 * view is a snapshot without the reply, and the stream settles it afterwards: a session this
 * browser has not watched is seeded without applying, so the layout must arrive as a live frame.
 *
 * The second journey streams a reply in two steps, the layout part while it is still running and
 * the settle after, then undoes the turn from its card and a following turn with Cmd+Z.
 *
 * The third journey shows a figure of a solved network open on Map, which switches the tab to
 * Results and rings the figure, and undo returns it to Map.
 */
import { randomUUID } from "node:crypto"
import path from "node:path"
import { expect, test, type Page } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { stubAssistantReply, stubAssistantTimeline } from "../helpers/assistant"

const CHANGE_LINE = "Opened the network next to the map"

/** The record of a turn the server undid without touching any file, run or report. */
const UNDONE = {
  stopped_runs: [],
  kept_runs: [],
  kept_reports: [],
  kept_files: [],
  study_steps: [],
  restored_files: 0,
}

/** Answers the undo route as a server that reverted nothing, recording each requested path. */
async function stubUndo(page: Page, paths: string[]) {
  await page.route(/\/api\/v1\/agent\/sessions\/[^/]+\/messages\/[^/]+\/undo$/, (route) => {
    paths.push(new URL(route.request().url()).pathname)
    return route.fulfill({
      json: { undone: UNDONE },
    })
  })
}

/** The ordered pills of every pane, by `kind:id`, as the stage renders them. */
async function panes(page: Page): Promise<string[][]> {
  return page.locator("[data-group-id]").evaluateAll((els) =>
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
        // The network joins the map's group as a tab.
        layout: {
          type: "pane",
          active: 1,
          tabs: [
            { kind: "map", id: mapId },
            { kind: "network", id: network.path },
          ],
        },
        adds: [{ surface: { kind: "network", id: network.path }, slot: "main", anchor: null }],
        lines: [CHANGE_LINE],
      },
    ],
  })

  // Cmd+Z on the turn asks the server to undo it first.
  await stubUndo(page, [])
  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands").fill("Open Project")
  await page.getByRole("option", { name: "Open Project" }).click()
  await page.getByRole("button", { name: mapName }).click()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await page.keyboard.press("Escape")
  const before = await panes(page)
  release()

  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  const placed = page.locator('[data-pill^="network:"]')
  await expect(placed.getByRole("img", { name: "Placed by the assistant" })).toBeVisible()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()

  // One Cmd+Z undoes the whole rearrangement. No text field has focus.
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  // The server answers before the tabs revert.
  await expect.poll(() => panes(page)).toEqual(before)

  // The same stream after a reload, where the record knows the part, so the stage stays as it was.
  await page.reload()
  await expect(page.getByText(CHANGE_LINE)).toBeVisible()
  await page.waitForTimeout(1000)
  await expect(page.locator("[data-group-id]")).toHaveCount(1)
  await expect(page.locator('[data-pill^="network:"]')).toHaveCount(0)
})

const text = (t: string) => ({ type: "text", text: t })

/** The card as the server sends it, live while the turn runs and final once it settles. */
const card = (extra: object) => ({
  type: "change-card",
  undoable: true,
  files: [],
  opened: [],
  runs: [],
  reports: [],
  study_steps: [],
  live: false,
  ...extra,
})

/** The layout part after one step: `tabs` are the group's tabs and `active` the shown one. */
const layoutPart = (tabs: { kind: string; id: string }[], active: number) => ({
  type: "layout",
  layout: { type: "pane", active, tabs },
  adds: [{ surface: tabs[tabs.length - 1], slot: "main", anchor: null }],
  lines: ["Opened a tab next to the map"],
})

test("a report opens mid-reply, undo from the card and Cmd+Z take turns back", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-undo-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const network = await importFixtureNetwork(request, projectId, `e2e-network-${suffix}`)
  const mapName = `e2e-map-${suffix}`
  const map = await request.post("/api/v1/maps/", {
    data: { project_id: projectId, name: mapName },
  })
  expect(map.status(), await map.text()).toBeLessThan(300)
  const { id: mapId } = (await map.json()) as { id: string }
  const reportTitle = `e2e-report-${suffix}`
  const report = await request.post("/api/v1/reports/", {
    data: { name: reportTitle, project_id: projectId, markdown: "Findings." },
  })
  expect(report.status(), await report.text()).toBe(201)
  const { id: reportId } = (await report.json()) as { id: string }

  const timeline = await stubAssistantTimeline(page, { projectId, name: "Undo journey session" })
  timeline.seed({ id: randomUUID(), role: "user", parts: [text("Open a report")] })
  const undone: string[] = []
  await stubUndo(page, undone)

  await page.goto(`/projects/${projectId}`)
  await expect(page.locator("[data-empty-stage]")).toBeVisible()
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands").fill("Open Project")
  await page.getByRole("option", { name: "Open Project" }).click()
  await page.getByRole("button", { name: mapName }).click()
  await expect(page.locator('[data-pill^="map:"]')).toBeVisible()
  await page.keyboard.press("Escape")
  const before = await panes(page)
  const composer = page.getByPlaceholder(/Ask/).first()
  await composer.focus()

  // Turn one: the layout part arrives while the reply is still running.
  const firstId = randomUUID()
  const firstTabs = [
    { kind: "map", id: mapId },
    { kind: "report", id: reportId },
  ]
  const reportParts = {
    reports: [{ report_id: reportId, title: reportTitle, action: "created" }],
    opened: [{ slot: "main", count: 1 }],
  }
  await timeline.message({ id: firstId, role: "assistant", status: "streaming", parts: [] })
  await timeline.part(firstId, 0, layoutPart(firstTabs, 1))
  await timeline.part(firstId, 1, card({ ...reportParts, live: true, undoable: false }))
  const reportPill = page.locator('[data-pill^="report:"]')
  await expect(reportPill).toBeVisible()
  await expect(reportPill).toHaveAttribute("aria-selected", "true")
  await expect(page.getByTestId("change-card-header")).toHaveText(/This turn so far/)
  await expect(page.getByRole("button", { name: "Undo turn" })).toHaveCount(0)
  await expect(composer).toBeFocused()

  await timeline.message({
    id: firstId,
    role: "assistant",
    parts: [text("Opened the report."), layoutPart(firstTabs, 1), card(reportParts)],
  })
  await expect(page.getByTestId("change-card-header")).toHaveText(/This turn changed/)
  await expect(reportPill).toBeVisible()

  // Undo from the card: the route is asked, then the server's card marks the turn undone.
  await page.getByRole("button", { name: "Undo turn" }).click()
  await expect
    .poll(() => undone)
    .toEqual([`/api/v1/agent/sessions/${timeline.sessionId}/messages/${firstId}/undo`])
  await timeline.message({
    id: firstId,
    role: "assistant",
    parts: [
      text("Opened the report."),
      layoutPart(firstTabs, 1),
      card({
        ...reportParts,
        undone: UNDONE,
      }),
    ],
  })
  await expect(page.getByTestId("change-card-header")).toHaveText(/Turn undone/)
  await expect(reportPill).toHaveCount(0)
  expect(await panes(page)).toEqual(before)
  await expect(page.locator('[data-pill^="map:"]')).toHaveAttribute("aria-selected", "true")
  await expect(page.getByRole("button", { name: "Undo turn" })).toHaveCount(0)

  // Turn two is the last undo entry, so Cmd+Z undoes it and Shift+Cmd+Z puts nothing back.
  const secondId = randomUUID()
  const secondTabs = [
    { kind: "map", id: mapId },
    { kind: "network", id: network.path },
  ]
  await timeline.message({ id: randomUUID(), role: "user", parts: [text("And the network")] })
  await timeline.message({ id: secondId, role: "assistant", status: "streaming", parts: [] })
  await timeline.part(secondId, 0, layoutPart(secondTabs, 1))
  const networkPill = page.locator('[data-pill^="network:"]')
  await expect(networkPill).toBeVisible()
  const second = [
    text("Opened the network."),
    layoutPart(secondTabs, 1),
    card({ opened: [{ slot: "main", count: 1 }] }),
  ]
  await timeline.message({ id: secondId, role: "assistant", parts: second })
  await expect(page.getByRole("button", { name: "Undo turn" })).toBeVisible()

  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect.poll(() => undone.length).toBe(2)
  expect(undone[1]).toBe(`/api/v1/agent/sessions/${timeline.sessionId}/messages/${secondId}/undo`)
  await expect(networkPill).toHaveCount(0)
  await expect.poll(() => panes(page)).toEqual(before)
  await page.keyboard.press("ControlOrMeta+Shift+z")
  await page.waitForTimeout(500)
  await expect(networkPill).toHaveCount(0)
  expect(undone).toHaveLength(2)

  // A reload replays both turns from the snapshot, which applies nothing.
  await timeline.message({
    id: secondId,
    role: "assistant",
    parts: [
      ...second.slice(0, 2),
      card({
        opened: [{ slot: "main", count: 1 }],
        undone: UNDONE,
      }),
    ],
  })
  await timeline.synced()
  await page.reload()
  await expect(page.getByText("Opened the network.")).toBeVisible()
  await expect(page.getByTestId("change-card-header")).toHaveText([/Turn undone/, /Turn undone/])
  await page.waitForTimeout(1000)
  await expect(reportPill).toHaveCount(0)
  await expect(networkPill).toHaveCount(0)
  expect(undone).toHaveLength(2)
})

const SOLVED = path.join(__dirname, "..", "fixtures", "network-solved.nc")

test("showing a figure opens its section and rings it, undo returns to Map", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", { data: { name: `e2e-show-${suffix}` } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const { path: recordPath } = await importFixtureNetwork(
    request,
    projectId,
    `e2e-solved-${suffix}`,
    SOLVED,
  )

  const boardResponse = await request.get(`/api/v1/projects/${projectId}/boards/results`, {
    params: { scope_id: recordPath },
  })
  expect(boardResponse.status(), await boardResponse.text()).toBe(200)
  const { figures } = (await boardResponse.json()) as { figures: { entry_id: string }[] }
  expect(figures.length, "the solved network's board has a figure").toBeGreaterThan(0)
  const entryId = figures[0].entry_id

  const release = await stubAssistantReply(page, {
    projectId,
    name: "Show figure session",
    prompt: "Show the energy flows",
    parts: [
      {
        type: "layout",
        layout: { type: "pane", active: 0, tabs: [{ kind: "network", id: recordPath }] },
        adds: [
          {
            surface: { kind: "network", id: recordPath },
            slot: "main",
            anchor: null,
            section: "results",
            item: entryId,
          },
        ],
        lines: ["Showed the figure on Results"],
      },
    ],
  })
  const undone: string[] = []
  await stubUndo(page, undone)

  await page.goto(`/projects/${projectId}/networks/${recordPath}?section=map`)
  const pill = page.locator('[data-pill^="network:"]')
  await expect(pill).toHaveAttribute("aria-selected", "true")
  await expect(page.getByRole("tab", { name: "Map", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  release()

  await expect(page.getByText("Showed the figure on Results")).toBeVisible()
  await expect(page.getByRole("tab", { name: "Results", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  const figure = page.locator(`#board-${entryId}`)
  await expect(figure).toHaveAttribute("data-ringed", /.*/, { timeout: 60_000 })
  // The smooth scroll ends with the figure at the top of the pane, below the tab strip.
  await expect.poll(async () => (await figure.boundingBox())?.y ?? Infinity).toBeLessThan(250)

  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  await page.keyboard.press("ControlOrMeta+z")
  await expect.poll(() => undone.length).toBe(1)
  await expect(page.getByRole("tab", { name: "Map", exact: true })).toHaveAttribute(
    "aria-selected",
    "true",
  )
  await expect(pill).toHaveCount(1)
})
