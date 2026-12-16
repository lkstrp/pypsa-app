import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { expect, it, vi } from "vitest"
import { PlaceholderSurface } from "./PlaceholderSurface"

it("shows the raw token and offers a close action", async () => {
  const onClose = vi.fn()
  render(<PlaceholderSurface token="chart.abc" onClose={onClose} />)
  expect(screen.getByText("chart.abc")).toBeInTheDocument()
  expect(screen.getByText("This item is unavailable")).toBeInTheDocument()
  await userEvent.click(screen.getByRole("button", { name: /close/i }))
  expect(onClose).toHaveBeenCalledOnce()
})
