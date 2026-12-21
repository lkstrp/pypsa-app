/** The route-level fallback is the plain ground and never mimics a page. */
import { act, render, screen } from "@testing-library/react"
import { Suspense, lazy } from "react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { RouteFallback } from "./RouteFallback"

const Never = lazy(() => new Promise<{ default: () => null }>(() => {}))

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

describe("RouteFallback", () => {
  it("shows no page-shaped placeholder while a route suspends", () => {
    const { container } = render(
      <Suspense fallback={<RouteFallback />}>
        <Never />
      </Suspense>,
    )
    expect(container.querySelector("[aria-busy]")).toBeNull()
    expect(container.querySelector('[data-slot="card"]')).toBeNull()
    expect(container.querySelector('[data-slot="skeleton"]')).toBeNull()
    expect(container.querySelector("svg")).toBeNull()
  })

  it("shows a spinner only after 300 ms", () => {
    const { container } = render(
      <Suspense fallback={<RouteFallback />}>
        <Never />
      </Suspense>,
    )
    act(() => {
      vi.advanceTimersByTime(299)
    })
    expect(container.querySelector("svg")).toBeNull()
    act(() => {
      vi.advanceTimersByTime(1)
    })
    expect(container.querySelector("svg.animate-spin")).not.toBeNull()
    expect(screen.queryByRole("progressbar")).toBeNull()
  })
})
