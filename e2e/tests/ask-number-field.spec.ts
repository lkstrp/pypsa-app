/** In a narrow chat, the number fields of the assistant's question card show their whole value. */
import { randomUUID } from "node:crypto"
import { expect, test } from "@playwright/test"

import { importFixtureNetwork } from "../helpers/api"
import { openView } from "../helpers/shell"

// With the Explorer and a tab open, this width leaves the chat its narrowest column.
test.use({ viewport: { width: 1280, height: 800 } })

const PRICES = [
  {
    kind: "number",
    key: "co2_price",
    question: "What CO2 price do you assume per horizon?",
    unit: "EUR/t CO2 eq",
    fields: [
      { name: "y2030", label: "2030", default: 100 },
      { name: "y2050", label: "2050", default: 1500 },
    ],
  },
]

for (const { digits, message, value } of [
  { digits: "three", message: "!ask", value: "100" },
  { digits: "four", message: `!ask\n${JSON.stringify(PRICES)}`, value: "1500" },
]) {
  test(`a number field shows all ${digits} digits in a narrow chat`, async ({ page, request }) => {
    const key = randomUUID().slice(0, 8)
    const project = await request.post("/api/v1/projects/", {
      data: { name: `e2e-ask-number-${key}` },
    })
    expect(project.status(), await project.text()).toBe(201)
    const { id: projectId } = (await project.json()) as { id: string }
    await importFixtureNetwork(request, projectId, `ask-${key}`)

    await page.goto(`/projects/${projectId}`)
    const composer = page.getByRole("textbox", { name: /Describe|Ask/ })
    await composer.fill(message)
    await composer.press("Enter")
    const field = page.getByRole("spinbutton", { name: "2050" })
    await expect(field).toHaveValue(value)

    const explorer = await openView(page, "Explorer")
    await explorer.getByRole("button", { name: /e2e fixture network/ }).click()
    await expect(page.locator("[data-group-id]").first()).toBeVisible()

    // The columns resize as the tab opens, so measure only once the chat is narrow and at rest.
    const chat = page.getByRole("region", { name: "Chat", exact: true })
    let lastWidth = 0
    await expect
      .poll(
        async () => {
          const width = (await chat.boundingBox())?.width ?? 0
          const settled = width === lastWidth && width > 0 && width < 340
          lastWidth = width
          return settled
        },
        { intervals: [250] },
      )
      .toBe(true)

    await expect
      .poll(() =>
        field.evaluate((input: HTMLInputElement) => input.scrollWidth - input.offsetWidth),
      )
      .toBeLessThanOrEqual(0)
  })
}
