/**
 * Regression test for lkslab/pypsa-app#305. A long project name must truncate
 * inside the title bar's project switcher instead of pushing the trigger into
 * the undo, redo and On stage controls beside it.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

// Phone width, because the whole name fits on a desktop-wide title bar and the ellipsis check would never hold.
test.use({ viewport: { width: 390, height: 844 } })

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
