/** The shell's landmarks, shared by the journeys. */
import { expect, type Locator, type Page } from "@playwright/test"

export const rail = (page: Page): Locator => page.getByRole("navigation", { name: "Rail" })

/** Open the command palette from the rail. */
export async function openPalette(page: Page): Promise<void> {
  await rail(page).getByRole("button", { name: "Search and commands" }).click()
}

/** Open a view from the rail, where it must not already be open. Returns its region. */
export async function openView(page: Page, name: "Chats" | "Explorer"): Promise<Locator> {
  await rail(page).getByRole("button", { name, exact: true }).click()
  const view = page.getByRole("region", { name, exact: true })
  await expect(view).toBeVisible()
  return view
}

/** A project with no tab open: the chat stands alone, with no group beside it. */
export async function expectChatOnly(page: Page): Promise<void> {
  await expect(page.getByRole("region", { name: "Chat" })).toBeVisible()
  await expect(page.locator("[data-group-id]")).toHaveCount(0)
}

/** The phone's slim bar. */
export const phoneBar = (page: Page): Locator => page.getByRole("banner")

/** The phone's sidebar drawer. */
export const drawer = (page: Page): Locator => page.getByRole("dialog", { name: "Sidebar" })

/** The Tabs half of the phone bar's switch. */
export const tabsSwitch = (page: Page): Locator =>
  phoneBar(page).getByRole("button", { name: /^Tabs, \d+ open$/ })

export async function openDrawer(page: Page): Promise<void> {
  await phoneBar(page).getByRole("button", { name: "Open sidebar" }).click()
  await expect(drawer(page)).toBeVisible()
}
