import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { expect, it, vi } from "vitest"
import { ApiError, NetworkError } from "@/lib/api/errors"
import { PaneState } from "./PaneState"

it("missing names the noun, shows the token and closes the tab", async () => {
  const onClose = vi.fn()
  render(<PaneState kind="missing" noun="report" token="report.abc" onClose={onClose} />)
  expect(screen.getByText("This report no longer exists")).toBeInTheDocument()
  expect(screen.getByText("report.abc")).toBeInTheDocument()
  await userEvent.click(screen.getByRole("button", { name: "Close tab" }))
  expect(onClose).toHaveBeenCalledOnce()
})

it("error says the server was slow for a network failure and retries", async () => {
  const onRetry = vi.fn()
  render(
    <PaneState
      kind="error"
      noun="run"
      error={new NetworkError(new TypeError("Failed to fetch"))}
      onRetry={onRetry}
    />,
  )
  expect(screen.getByText("Could not load this run")).toBeInTheDocument()
  expect(
    screen.getByText("The server did not answer in time. Your layout is safe."),
  ).toBeInTheDocument()
  await userEvent.click(screen.getByRole("button", { name: "Retry" }))
  expect(onRetry).toHaveBeenCalledOnce()
})

it("error shows a plain sentence for an API error, and Details holds the raw message", async () => {
  render(
    <PaneState
      kind="error"
      noun="run"
      error={new ApiError(500, "Disk is full")}
      onRetry={() => {}}
    />,
  )
  expect(screen.getByText(/Your layout is safe/)).toBeInTheDocument()
  expect(screen.queryByText("Disk is full")).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole("button", { name: /Details/ }))
  expect(await screen.findByText("Disk is full")).toBeVisible()
})

it("error shows the slow-server line for a timeout", () => {
  render(
    <PaneState
      kind="error"
      noun="run"
      error={new DOMException("signal timed out", "TimeoutError")}
      onRetry={() => {}}
    />,
  )
  expect(screen.getByText(/did not answer in time/)).toBeInTheDocument()
})
