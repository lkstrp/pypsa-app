/**
 * Regression test for lkslab/pypsa-app#305. A long project name must truncate
 * inside the title bar's project switcher instead of pushing the trigger into
 * the undo, redo and On stage controls beside it.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

// On a desktop-wide title bar the whole name fits, so the ellipsis check
// below would never hold. At phone width the menu, undo/redo, On stage and the
// chat toggle share the row, and the name has to clip.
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
