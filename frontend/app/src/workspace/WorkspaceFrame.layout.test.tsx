/**
 * The frame over the real panel group, unmocked: the group validates every
 * layout against the panels registered at that moment, which a mock never does.
 */
import { useState } from "react"
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { renderApp, stubFetch } from "@/test/query-harness"
import { WorkspaceFrame } from "./WorkspaceFrame"

function Harness() {
  const [chatOnly, setChatOnly] = useState(true)
  return (
    <>
      <button onClick={() => setChatOnly(false)}>bring in the stage</button>
      <WorkspaceFrame assistant={<div data-testid="chat-pane" />} chatOnly={chatOnly}>
        <div data-testid="stage" />
      </WorkspaceFrame>
    </>
  )
}

describe("WorkspaceFrame over the real panel group", () => {
  it("leaving chat-only brings in the stage and keeps the column's DOM node", async () => {
    renderApp(<Harness />, { route: "/projects/A", stub: stubFetch() })
    const chat = await screen.findByTestId("chat-pane")
    expect(document.getElementById("editor-area")).toBeNull()
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "bring in the stage" }))

    expect(await screen.findByTestId("stage")).toBeInTheDocument()
    expect(screen.queryByText(/could not be displayed/i)).not.toBeInTheDocument()
    expect(screen.getByTestId("chat-pane")).toBe(chat)
  })
})
