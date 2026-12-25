/**
 * Journey 1: a signed-out visitor logs in and lands on Start.
 *
 * The one journey that must start anonymous, so it throws away the session the
 * `setup` project stored. Journeys 2 and 3 omit this `test.use` and inherit it.
 */
import { expect, test } from "@playwright/test"
import { E2E_USER, ensureUser } from "../helpers/api"
import { rail } from "../helpers/shell"

test.use({ storageState: { cookies: [], origins: [] } })

test("logging in from the landing page lands on Start", async ({ page, request }) => {
  // The stack may be cold. Without an admin, /login bounces to /setup.
  await ensureUser(request)

  // Anonymous, the shell's auth gate sends the root route to the login form.
  await page.goto("/")
  await expect(page).toHaveURL(/\/login/)
  await expect(page.getByRole("heading", { name: "Sign in to your account" })).toBeVisible()

  await page.getByLabel("Username or email").fill(E2E_USER.username)
  await page.getByLabel("Password", { exact: true }).fill(E2E_USER.password)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()

  // `next` was `/`, which the route table sends to Start.
  await expect(page).toHaveURL(/\/projects\/new$/)
  await expect(page.getByRole("heading", { name: "What do you want to model?" })).toBeVisible()
  await expect(rail(page)).toBeVisible()
})
