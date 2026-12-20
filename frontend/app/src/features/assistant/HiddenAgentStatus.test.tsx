import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { KEYS } from "@/lib/keys"
import { HiddenAgentStatus } from "./HiddenAgentStatus"

describe("HiddenAgentStatus", () => {
  it("announces the phrase with the chat shortcut and stops on click", async () => {
    const onStop = vi.fn()
    render(
      <TooltipProvider>
        <HiddenAgentStatus status={{ phrase: "running code", busy: true }} onStop={onStop} />
      </TooltipProvider>,
    )
    const pill = screen.getByRole("status")
    expect(pill).toHaveTextContent("Agent is running code")
    expect(pill).toHaveTextContent(`${KEYS.chat} chat`)
    expect(pill.parentElement).toBe(document.body)

    await userEvent.click(screen.getByRole("button", { name: "Stop" }))
    expect(onStop).toHaveBeenCalledOnce()
  })
})
