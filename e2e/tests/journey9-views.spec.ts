/** Journey 9: the rail's Explorer and Chats views beside a report and two chats. */
import { randomUUID } from "node:crypto"
import { expect, test, type APIRequestContext } from "@playwright/test"

import { createDocument } from "../helpers/api"
import { expectChatOnly, openView } from "../helpers/shell"

/** A session holding one user message, which the stack's fake model answers. */
async function createChat(
  request: APIRequestContext,
  projectId: string,
  name: string,
  prompt: string,
) {
  const created = await request.post("/api/v1/agent/sessions/", {
    data: { name, project_id: projectId },
  })
  expect(created.status(), await created.text()).toBe(201)
  const { id } = (await created.json()) as { id: string }
  const posted = await request.post(`/api/v1/agent/sessions/${id}/messages`, {
    data: { content: prompt },
  })
  expect(posted.ok(), await posted.text()).toBeTruthy()
}

test("views: open a report from the Explorer, switch chat, keep the view on reload", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const project = await request.post("/api/v1/projects/", {
    data: { name: `e2e-views-${suffix}` },
  })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }
  const title = `e2e-report-${suffix}`
  const reportId = await createDocument(request, projectId, "report", title, {
    markdown: "Findings.",
  })
  const chats = ["first", "second"].map((n) => ({
    name: `e2e-chat-${n}-${suffix}`,
    prompt: `The ${n} question ${suffix}`,
  }))
  for (const chat of chats) await createChat(request, projectId, chat.name, chat.prompt)

  await page.goto(`/projects/${projectId}`)
  await expectChatOnly(page)

  const explorer = await openView(page, "Explorer")
  const row = explorer.getByRole("button", { name: title })
  await row.click()
  await expect(page.locator(`[data-pill="report:${reportId}"]`)).toBeVisible()
  await expect(explorer).toBeVisible()
  await expect(row).toHaveAttribute("aria-current", "true")

  const view = await openView(page, "Chats")
  await expect(explorer).toHaveCount(0)
  const thread = page.getByRole("region", { name: "Chat", exact: true })
  for (const chat of chats) {
    const chatRow = view.getByRole("button", { name: chat.name })
    await chatRow.click()
    await expect(chatRow).toHaveAttribute("aria-current", "true")
    await expect(thread.getByText(chat.prompt, { exact: true })).toBeVisible()
    for (const other of chats.filter((c) => c !== chat)) {
      await expect(thread.getByText(other.prompt, { exact: true })).toHaveCount(0)
    }
  }

  await page.reload()
  await expect(view).toBeVisible()
  await expect(thread.getByText(chats[1].prompt, { exact: true })).toBeVisible()
})
