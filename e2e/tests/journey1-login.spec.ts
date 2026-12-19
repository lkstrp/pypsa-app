/**
 * Journey 1: a signed-out visitor logs in and reaches the projects list, or the new-project chat on a fresh instance.
 *
 * The one journey that must start anonymous, so it throws away the session the
 * `setup` project stored. Journeys 2 and 3 omit this `test.use` and inherit it.
 */
import { expect, test } from "@playwright/test"
import { E2E_USER, ensureUser } from "../helpers/api"

test.use({ storageState: { cookies: [], origins: [] } })

test("logging in from the landing page lands on the projects list or the new-project chat", async ({
  page,
  request,
}) => {
  // The stack may be cold. Without an admin, /login bounces to /setup.
  await ensureUser(request)

  // Anonymous, the shell's auth gate sends the root route to the login form.
  await page.goto("/")
  await expect(page).toHaveURL(/\/login/)
  await expect(page.getByRole("heading", { name: "Sign in to your account" })).toBeVisible()

  await page.getByLabel("Username or email").fill(E2E_USER.username)
  await page.getByLabel("Password", { exact: true }).fill(E2E_USER.password)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()

  // `next` was "/", which the route table sends to the projects list, or to
  // /projects/new while the user has no projects.
  await expect(page).toHaveURL(/\/projects(\/new)?$/)
  if (page.url().endsWith("/projects/new")) {
    await expect(
      page.getByRole("heading", { name: "Where would you like to start?" }),
    ).toBeVisible()
  } else {
    await expect(page.getByRole("link", { name: "PyPSA - all projects" })).toBeVisible()
  }
})
