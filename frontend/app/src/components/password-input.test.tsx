/** The reveal toggle must be reachable by name, not just by shape, so this asserts its aria-label rather than a class or icon. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { PasswordField, PasswordInput } from "./password-input"
import { isValidPassword } from "./password-rule"

/** A real <label> ties the field to a name, the same way FieldLabel does in callers. */
function setup(props: Partial<React.ComponentProps<typeof PasswordInput>> = {}) {
  const onChange = vi.fn()
  render(
    <div>
      <label htmlFor="pw">Password</label>
      <PasswordInput id="pw" value="secret" onChange={onChange} {...props} />
    </div>,
  )
  return { onChange, input: screen.getByLabelText("Password") }
}

describe("PasswordInput", () => {
  it("masks by default and reveals on toggle", async () => {
    const user = userEvent.setup()
    const { input } = setup()

    expect(input).toHaveAttribute("type", "password")

    await user.click(screen.getByRole("button", { name: "Show password" }))
    expect(input).toHaveAttribute("type", "text")

    await user.click(screen.getByRole("button", { name: "Hide password" }))
    expect(input).toHaveAttribute("type", "password")
  })

  it("reports edits through onChange", async () => {
    const user = userEvent.setup()
    const { onChange, input } = setup({ value: "" })

    await user.type(input, "x")
    expect(onChange).toHaveBeenCalledWith("x")
  })
})

describe("PasswordField", () => {
  const field = (value: string) =>
    render(<PasswordField id="pw" label="Password" value={value} onChange={() => {}} />)

  it("describes the rule, then errors below 15 characters", () => {
    const hint = "At least 15 characters. A few words work well."
    const { rerender } = field("")
    expect(screen.getByText(hint)).not.toHaveAttribute("role", "alert")
    expect(screen.getByLabelText("Password")).not.toHaveAttribute("aria-invalid", "true")

    rerender(<PasswordField id="pw" label="Password" value={"x".repeat(14)} onChange={() => {}} />)
    expect(screen.getByRole("alert")).toHaveTextContent(hint)
    expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true")

    rerender(<PasswordField id="pw" label="Password" value={"x".repeat(15)} onChange={() => {}} />)
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.getByLabelText("Password")).not.toHaveAttribute("aria-invalid", "true")
  })

  it("passes the lg size to its input group", () => {
    render(<PasswordField id="pw" label="Password" value="" onChange={() => {}} size="lg" />)
    expect(screen.getByLabelText("Password").closest('[data-slot="input-group"]')).toHaveAttribute(
      "data-variant",
      "lg",
    )
  })

  it("isValidPassword needs 15 characters and nothing else", () => {
    expect(isValidPassword("x".repeat(14))).toBe(false)
    expect(isValidPassword("x".repeat(15))).toBe(true)
    expect(isValidPassword("a few plain words")).toBe(true)
  })
})
