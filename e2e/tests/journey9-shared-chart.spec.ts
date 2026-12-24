/**
 * Journey 9: Adjust on a board's chart lists the report sharing it and asks where the
 * change applies, with nothing sent to the chat.
 */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { createDocument, importFixtureNetwork } from "../helpers/api"

test("Adjust on a board lists the report that cites the chart and offers both choices", async ({
  page,
  request,
}) => {
  const suffix = randomUUID().slice(0, 8)
  const reportName = `e2e-shared-${suffix}`
  const project = await request.post("/api/v1/projects/", { data: { name: reportName } })
  expect(project.status(), await project.text()).toBe(201)
  const { id: projectId } = (await project.json()) as { id: string }

  const network = await importFixtureNetwork(request, projectId, `e2e-network-${suffix}`)

  // `installed_capacity` needs no optimization results, so the unsolved fixture draws.
  const title = `Shared capacity ${suffix}`
  const added = await request.post(`/api/v1/projects/${projectId}/boards/results/entries`, {
    params: { scope_id: network.path },
    data: {
      title,
      definition: {
        source: "statistics",
        form: "bar",
        networks: [network.path],
        query: { metric: "installed_capacity" },
      },
    },
  })
  expect(added.status(), await added.text()).toBe(200)
  const { figures } = (await added.json()) as {
    figures: { entry_id: string; title: string; document: { address: string } | null }[]
  }
  const figure = figures.find((f) => f.title === title)
  expect(figure?.document, "the added figure shows a chart of its own").toBeTruthy()

  await createDocument(request, projectId, "report", reportName, {
    markdown: `::chart{address="${figure!.document!.address}"}`,
  })

  await page.goto(`/projects/${projectId}/networks/${network.path}`)
  const section = page.locator(`#board-${figure!.entry_id}`)
  await expect(section.locator("canvas").first()).toBeVisible({ timeout: 60_000 })
  await section.getByRole("button", { name: "Adjust", exact: true }).click()

  const popover = page.getByRole("dialog")
  await expect(popover.getByText("Also used in")).toBeVisible()
  await expect(popover.getByText(reportName)).toBeVisible()
  await expect(popover.getByRole("button", { name: "Change everywhere" })).toBeVisible()
  await expect(popover.getByRole("button", { name: "Change only here" })).toBeVisible()
})
