/** Journey 8: rebind Toggle chat in Settings, and the new key survives a reload and shows in the shortcut list. */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"

test("a rebound chat shortcut survives a reload and shows in the list", async ({
  page,
  request,
}) => {
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-shortcuts-${randomUUID().slice(0, 8)}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  // An empty project is chat-only and has no chat separator, so seed a ready network first.
  await importFixtureNetwork(request, projectId, `shortcuts-${randomUUID().slice(0, 8)}`)

  await page.goto(`/projects/${projectId}`)
  await expect(page.getByRole("separator", { name: "Resize chat" })).toBeVisible()

  await page.getByRole("button", { name: "Account" }).click()
  await page.getByRole("menuitem", { name: "Settings" }).click()
  const settings = page.getByRole("dialog", { name: "Settings" })
  await settings.getByRole("tab", { name: "Shortcuts", exact: true }).click()
  const rebind = settings.getByRole("button", { name: "Rebind Toggle chat" })
  const before = await rebind.innerText()
  await rebind.click()
  await page.keyboard.press("ControlOrMeta+Shift+J")
  await expect(rebind).not.toHaveText(before)
  const rebound = (await rebind.innerText()).trim()
  await page.keyboard.press("Escape")
  await expect(settings).toBeHidden()

  await page.reload()
  await expect(page.getByRole("separator", { name: "Resize chat" })).toBeVisible()
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())

  // The old key is dead.
  await page.keyboard.press("ControlOrMeta+J")
  await page.waitForTimeout(300)
  await expect(page.getByRole("separator", { name: "Resize chat" })).toBeVisible()

  await page.keyboard.press("ControlOrMeta+Shift+J")
  await expect(page.getByRole("separator", { name: "Show chat" })).toBeVisible()
  await page.keyboard.press("ControlOrMeta+Shift+J")
  await expect(page.getByRole("separator", { name: "Resize chat" })).toBeVisible()

  await page.keyboard.press("ControlOrMeta+/")
  const list = page.getByRole("dialog", { name: "Keyboard shortcuts" })
  await expect(list).toBeVisible()
  const row = list.getByRole("listitem").filter({ hasText: "Toggle chat" })
  await expect(row).toContainText(rebound)
})
