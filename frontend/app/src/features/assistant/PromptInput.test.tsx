import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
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

  it("keeps Attach and Dictate as plain buttons that never submit", async () => {
    const onSubmit = vi.fn()
    render(
      <PromptInput
        onSubmit={onSubmit}
        status="ready"
        onStop={vi.fn()}
        value="text"
        onChange={vi.fn()}
      />,
    )
    for (const name of ["Attach", "Dictate"]) {
      const button = screen.getByRole("button", { name })
      expect(button).toHaveAttribute("type", "button")
      await userEvent.click(button)
    }
    expect(onSubmit).not.toHaveBeenCalled()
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
