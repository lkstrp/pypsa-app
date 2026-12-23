/** ChatPane tests: ChatPane.markdown.test.tsx. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { PROJECT, routeProject } from "@/test/query-harness"
import { assistantMessage, http, setup, installChatPaneLifecycle } from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

describe("ChatPane markdown", () => {
  it("renders a table and a fenced code block from a persisted text part", async () => {
    // The table's Add to report menu reads the chat's project.
    routeProject(http, { ...PROJECT, id: "p1" })
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [
              {
                type: "text",
                text: "| Carrier | GW |\n| --- | --- |\n| solar | 12 |\n\n```python\nn.statistics()\n```\n",
              },
            ],
          },
        }),
      ],
    })

    const table = await screen.findByRole("table")
    expect(table.textContent).toContain("solar")
    const code = await screen.findByText(/n\.statistics\(\)/)
    expect(code.closest("pre")).not.toBeNull()
  })

  it("gives a fenced code block a language label and a copy control but no download", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "```python\nn.statistics()\n```\n" }],
          },
        }),
      ],
    })

    const header = await screen.findByText("python")
    expect(header.closest('[data-streamdown="code-block-header"]')).not.toBeNull()
    await waitFor(() =>
      expect(document.querySelector('[data-streamdown="code-block-copy-button"]')).not.toBeNull(),
    )
    expect(document.querySelector('[data-streamdown="code-block-download-button"]')).toBeNull()
  })

  it("draws an image written as a workdir path from the project's workdir", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "![The proposed cable](figures/cable.png)\n" }],
          },
        }),
      ],
    })

    const image = await screen.findByAltText("The proposed cable")
    expect(image.getAttribute("src")).toBe("/api/v1/projects/p1/files/figures/cable.png?as=inline")
    expect(screen.queryByText(/Image blocked/)).toBeNull()
  })

  it("renders headings of three levels as headings with their text", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "# Alpha\n\n## Beta\n\n### Gamma\n" }],
          },
        }),
      ],
    })

    for (const [level, name] of [
      [1, "Alpha"],
      [2, "Beta"],
      [3, "Gamma"],
    ] as const) {
      expect(await screen.findByRole("heading", { level, name })).toBeDefined()
    }
  })

  it("renders a nested list as nested lists", async () => {
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "- outer\n  - inner\n" }],
          },
        }),
      ],
    })

    const inner = await screen.findByText("inner")
    expect(inner.closest("ul")?.parentElement?.closest("ul")).not.toBeNull()
  })

  it("copies a code block from the keyboard and offers no download", async () => {
    const user = userEvent.setup()
    setup({
      messages: [
        assistantMessage({
          parts: {
            version: 1,
            parts: [{ type: "text", text: "```python\nn.statistics()\n```\n" }],
          },
        }),
      ],
    })

    const copy = await screen.findByRole("button", { name: "Copy Code" })
    for (let i = 0; i < 20 && document.activeElement !== copy; i++) await user.tab()
    expect(document.activeElement).toBe(copy)
    await user.keyboard("{Enter}")
    await waitFor(async () => expect(await navigator.clipboard.readText()).toBe("n.statistics()\n"))
    expect(screen.queryByRole("button", { name: /download/i })).toBeNull()
  })
})
