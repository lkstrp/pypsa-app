/**
 * Journey 10: a second user of the same browser sees nothing of the first, who finds the tab
 * again on coming back.
 *
 * Starts signed out, because signing out the session the `setup` project stored would end it for
 * every later journey.
 */
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

import { createDocument, E2E_USER, ensureUser } from "../helpers/api"
import { openView, rail } from "../helpers/shell"

test.use({
  storageState: { cookies: [], origins: [] },
  // The Back step below needs the back-forward cache, which Playwright turns off and its default
  // headless shell lacks.
  channel: "chromium",
  launchOptions: { ignoreDefaultArgs: ["--disable-back-forward-cache"] },
})

interface Credentials {
  username: string
  password: string
}

const loginHeading = (page: Page) => page.getByRole("heading", { name: "Sign in to your account" })

async function signIn(page: Page, { username, password }: Credentials): Promise<void> {
  // Without a `next`, so that the sign-in lands on Start.
  await page.goto("/login")
  await page.getByLabel("Username or email").fill(username)
  await page.getByLabel("Password", { exact: true }).fill(password)
  await page.getByRole("button", { name: "Sign in", exact: true }).click()
  await expect(page).toHaveURL(/\/projects\/new$/)
  await expect(rail(page)).toBeVisible()
}

async function signOut(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Account" }).click()
  await page.getByRole("menuitem", { name: "Sign out" }).click()
  await expect(loginHeading(page)).toBeVisible()
}

test("a second user sees nothing of the first, whose tab is back later", async ({
  page,
  request,
}) => {
  await ensureUser(request)
  // The API calls run on a session of their own, which the sign-outs below leave open.
  const login = await request.post("/api/v1/auth/login", {
    data: { identifier: E2E_USER.username, password: E2E_USER.password },
  })
  expect(login.ok(), await login.text()).toBeTruthy()

  const suffix = randomUUID().slice(0, 8)
  const member = { username: `e2e-member-${suffix}`, password: `e2e-password-${suffix}` }
  const created = await request.post("/api/v1/admin/users", { data: member })
  expect(created.status(), await created.text()).toBe(201)
  const { id: memberId } = (await created.json()) as { id: string }

  const projectName = `e2e-second-user-${suffix}`
  const project = await request.post("/api/v1/projects/", { data: { name: projectName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  // Both can open the project, so only the browser's storage tells their views of it apart.
  const shared = await request.patch(`/api/v1/projects/${projectId}`, {
    data: { instance_visible: true },
  })
  expect(shared.ok(), await shared.text()).toBeTruthy()
  const title = `e2e-report-${suffix}`
  const reportId = await createDocument(request, projectId, "report", title, {
    markdown: "Findings.",
  })
  const pill = page.locator(`[data-pill="report:${reportId}"]`)

  // Kept in sessionStorage, because a restored page reloads at once.
  await page.addInitScript(() =>
    window.addEventListener("pageshow", (e) => {
      if (e.persisted) sessionStorage.setItem("e2e-restored", "yes")
    }),
  )
  await signIn(page, E2E_USER)
  await page.goto(`/projects/${projectId}`)
  await (await openView(page, "Explorer")).getByRole("button", { name: title }).click()
  await expect(pill).toBeVisible()

  await signOut(page)
  // `page.goBack()` waits for a load that a restored page never fires.
  await page.evaluate(() => history.back())
  await expect
    .poll(() => page.evaluate(() => sessionStorage.getItem("e2e-restored")).catch(() => null))
    .toBe("yes")
  await expect(loginHeading(page)).toBeVisible()

  // The recent projects render only once the project list has loaded.
  const listed = page.waitForResponse(
    (r) => new URL(r.url()).pathname === "/api/v1/projects/" && r.ok(),
  )
  await signIn(page, member)
  await (await listed).finished()
  await expect(page.getByText(projectName)).toHaveCount(0)
  const stored = await page.evaluate(
    (id) => Object.entries({ ...localStorage }).filter(([key]) => key.endsWith(`:${id}`)),
    memberId,
  )
  expect(stored.filter(([, value]) => value.includes(projectId))).toEqual([])
  await page.goto(`/projects/${projectId}`)
  await expect(
    (await openView(page, "Explorer")).getByRole("button", { name: title }),
  ).toBeVisible()
  await expect(pill).toHaveCount(0)

  await signOut(page)
  await signIn(page, E2E_USER)
  await page.goto(`/projects/${projectId}`)
  await expect(pill).toBeVisible()
})
