import { act, render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { formatBinding } from "@/lib/shortcuts/registry"
import { useShortcutStore } from "@/lib/shortcuts/store"
import { HiddenAgentStatus } from "./HiddenAgentStatus"

describe("HiddenAgentStatus", () => {
  afterEach(() => useShortcutStore.setState({ overrides: {} }))

  it("announces the phrase with the chat shortcut and stops on click", async () => {
    const onStop = vi.fn()
    render(
      <TooltipProvider>
        <HiddenAgentStatus status={{ phrase: "running code", busy: true }} onStop={onStop} />
      </TooltipProvider>,
    )
    const pill = screen.getByRole("status")
    expect(pill).toHaveTextContent("Agent is running code")
    expect(pill).toHaveTextContent(`${formatBinding("Mod+J")} chat`)
    expect(pill.parentElement).toBe(document.body)

    act(() => useShortcutStore.getState().setBinding("local", "chat.toggle", "Mod+Shift+J"))
    expect(pill).toHaveTextContent(`${formatBinding("Mod+Shift+J")} chat`)

    act(() => useShortcutStore.getState().setBinding("local", "chat.toggle", ""))
    expect(pill).not.toHaveTextContent("chat")

    await userEvent.click(screen.getByRole("button", { name: "Stop" }))
    expect(onStop).toHaveBeenCalledOnce()
  })
})
