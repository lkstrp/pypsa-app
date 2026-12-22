/**
 * The title bar's right-hand cluster in both states: undo and redo hidden on a
 * fresh stage and shown once it has history, on desktop and phone widths.
 * Also the regression test for lkslab/pypsa-app#305: a long project name must
 * truncate inside the switcher instead of pushing it into the controls beside it.
 */
import { randomUUID } from "node:crypto"
import { expect, test, type APIRequestContext, type Locator, type Page } from "@playwright/test"

const DESKTOP = { width: 1280, height: 800 }
const PHONE = { width: 390, height: 844 }

async function createProject(request: APIRequestContext, name: string): Promise<string> {
  const project = await request.post("/api/v1/projects/", { data: { name } })
  expect(project.status(), await project.text()).toBe(201)
  return ((await project.json()) as { id: string }).id
}

async function box(locator: Locator) {
  const b = await locator.boundingBox()
  if (!b) throw new Error(`${String(locator)} not rendered`)
  return { left: b.x, right: b.x + b.width, centre: b.x + b.width / 2 }
}

const undo = (page: Page) => page.getByRole("button", { name: "Undo", exact: true })
const redo = (page: Page) => page.getByRole("button", { name: "Redo", exact: true })
const account = (page: Page) => page.getByRole("button", { name: "Account" })
const commandBar = (page: Page) => page.locator('[data-slot="command-bar"]')

/** "Open Project" from the palette: one layout change, so the stage gains history. */
async function openProject(page: Page) {
  await page.getByRole("button", { name: "Type a command or search…" }).click()
  await page.getByPlaceholder("Search commands…").fill("Open Project")
  await page.getByRole("option", { name: "Open Project" }).click()
}

test.describe("desktop", () => {
  test.use({ viewport: DESKTOP })

  test("undo and redo appear once the stage has history", async ({ page, request }) => {
    const projectId = await createProject(request, `Title bar undo ${randomUUID().slice(0, 8)}`)
    await page.goto(`/projects/${projectId}`)
    // An empty project has nothing to stage, so the chat fills the page.
    await expect(page.getByPlaceholder("Describe a question or a scenario…")).toBeVisible()
    await expect(page.locator("[data-empty-stage]")).toHaveCount(0)

    // Fresh stage: no pair, and the account menu sits flush in the right padding.
    await expect(account(page)).toBeVisible()
    await expect(undo(page)).toHaveCount(0)
    await expect(redo(page)).toHaveCount(0)
    const bar = await box(page.locator('[data-slot="title-bar"]'))
    const accountBox = await box(account(page))
    expect(bar.right - accountBox.right).toBeLessThanOrEqual(12 + 1)
    const centreBefore = (await box(commandBar(page))).centre

    await openProject(page)
    await expect(page.locator('[data-pill^="library:"]')).toBeVisible()
    await expect(undo(page)).toBeEnabled()
    await expect(redo(page)).toBeVisible()
    await expect(redo(page)).toBeDisabled()

    // The command field stays on its axis while the cluster grows.
    const centreAfter = (await box(commandBar(page))).centre
    expect(Math.abs(centreAfter - centreBefore)).toBeLessThanOrEqual(1)
  })
})

test.describe("phone", () => {
  test.use({ viewport: PHONE })

  test("undo and redo appear once the stage has history", async ({ page, request }) => {
    const projectId = await createProject(request, `Title bar undo ${randomUUID().slice(0, 8)}`)
    await page.goto(`/projects/${projectId}`)

    const onStage = page.getByRole("button", { name: "On stage" })
    const chat = page.getByRole("button", { name: /^Show (assistant|stage)$/ })
    const trigger = page.getByRole("button", { name: "Switch project" })

    // Fresh stage: no pair, and On stage sits before the account menu. An empty
    // stage is chat-only, so the Chat toggle only shows once something is open.
    await expect(account(page)).toBeVisible()
    await expect(onStage).toBeVisible()
    await expect(undo(page)).toHaveCount(0)
    await expect(redo(page)).toHaveCount(0)
    expect((await box(onStage)).right).toBeLessThanOrEqual((await box(account(page))).left)
    const centreBefore = (await box(commandBar(page))).centre

    await openProject(page)
    await expect(undo(page)).toBeVisible()
    await expect(undo(page)).toBeEnabled()
    await expect(redo(page)).toBeVisible()
    await expect(redo(page)).toBeDisabled()

    // The switcher still ends before the first right-hand control, and On stage
    // and Chat keep their order before the account menu.
    await expect(chat).toBeVisible()
    expect((await box(trigger)).right).toBeLessThanOrEqual((await box(undo(page))).left)
    expect((await box(onStage)).right).toBeLessThanOrEqual((await box(chat)).left)
    expect((await box(chat)).right).toBeLessThanOrEqual((await box(account(page))).left)
    const centreAfter = (await box(commandBar(page))).centre
    expect(Math.abs(centreAfter - centreBefore)).toBeLessThanOrEqual(1)
  })
})

test.describe("phone, long name", () => {
  // Phone width, because the whole name fits on a desktop-wide title bar and the ellipsis check would never hold.
  test.use({ viewport: PHONE })

  test("a long project name truncates inside the title bar switcher", async ({ page, request }) => {
    // The bug report's own name with a unique suffix, so it stays unique on a
    // stack that is never reset.
    const projectName = `Minimal PyPSA-Eur Validator Run ${randomUUID().slice(0, 8)}`

    const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
    expect(project.status(), await project.text()).toBe(201)
    const { id: projectId } = (await project.json()) as { id: string }

    await page.goto(`/projects/${projectId}`)

    const trigger = page.getByRole("button", { name: "Switch project" })
    await expect(trigger).toContainText(projectName)

    // The row holds the logo and account menu with no rail.
    await expect(page.getByRole("link", { name: "PyPSA - all projects" })).toBeVisible()
    await expect(page.getByRole("button", { name: "Account" })).toBeVisible()

    // The trigger must end before the stage controls, not run under them.
    const onStage = page.getByRole("button", { name: "On stage" })
    const onStageBox = await onStage.boundingBox()
    const triggerBox = await trigger.boundingBox()
    if (!onStageBox || !triggerBox) throw new Error("On stage or switcher trigger not rendered")
    expect(triggerBox.x + triggerBox.width).toBeLessThanOrEqual(onStageBox.x)

    // And it must end inside because the name span is clipped to an ellipsis,
    // not because the title bar happened to fit the whole name.
    const name = trigger.locator("span.truncate")
    const { scrollWidth, clientWidth } = await name.evaluate((el) => ({
      scrollWidth: el.scrollWidth,
      clientWidth: el.clientWidth,
    }))
    expect(scrollWidth).toBeGreaterThan(clientWidth)
  })
})
