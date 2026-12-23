import { render, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { TooltipProvider } from "@/components/ui/tooltip"
import { PromptInput } from "./PromptInput"

function renderInput(props: { allowEmpty?: boolean } = {}) {
  render(
    <PromptInput
      onSubmit={vi.fn()}
      status="ready"
      onStop={vi.fn()}
      value=""
      onChange={vi.fn()}
      {...props}
    />,
  )
}

describe("PromptInput", () => {
  it("disables Send on empty text by default", () => {
    renderInput()
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
  })

  it("enables Send on empty text with allowEmpty", () => {
    renderInput({ allowEmpty: true })
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled()
  })

  it("swaps Send for Stop while streaming, and Stop calls onStop", async () => {
    const onStop = vi.fn()
    render(
      <PromptInput
        onSubmit={vi.fn()}
        status="streaming"
        onStop={onStop}
        value="x"
        onChange={vi.fn()}
      />,
    )
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "Stop" }))
    expect(onStop).toHaveBeenCalledTimes(1)
  })

  it("renders no Attach or Dictate button", () => {
    renderInput()
    expect(screen.queryByRole("button", { name: "Attach" })).toBeNull()
    expect(screen.queryByRole("button", { name: "Dictate" })).toBeNull()
  })

  it("shows the Send tooltip on hover when Send is enabled", async () => {
    render(
      <TooltipProvider>
        <PromptInput
          onSubmit={vi.fn()}
          status="ready"
          onStop={vi.fn()}
          value=""
          onChange={vi.fn()}
          allowEmpty
        />
      </TooltipProvider>,
    )
    await userEvent.hover(screen.getByRole("button", { name: "Send" }))
    // The popup is portalled out of the render container.
    await waitFor(() =>
      expect(document.querySelector('[data-slot="tooltip-content"]')).toHaveTextContent("Send"),
    )
  })

  it("renders the hint under the composer", () => {
    render(
      <PromptInput
        onSubmit={vi.fn()}
        status="ready"
        onStop={vi.fn()}
        value=""
        onChange={vi.fn()}
        hint="Pick a model"
      />,
    )
    expect(screen.getByText("Pick a model")).toBeTruthy()
  })
})
