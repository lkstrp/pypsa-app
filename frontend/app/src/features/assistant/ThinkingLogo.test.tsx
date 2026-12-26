import { render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { ThinkingLogo } from "./ThinkingLogo"

const pulse = () => document.querySelector('[data-slot="thinking-pulse"]')

describe("ThinkingLogo", () => {
  afterEach(() => vi.unstubAllGlobals())

  it("pulses all three dots", () => {
    render(<ThinkingLogo />)

    expect(screen.getByRole("status", { name: "Thinking" })).toBeInTheDocument()
    expect(pulse()!.querySelectorAll("circle")).toHaveLength(3)
    expect(pulse()!.querySelectorAll("circle")[1]).not.toHaveAttribute("style")
  })

  it("leaves out the Thinking caption under reduced motion when not captioned", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(prefers-reduced-motion: reduce)",
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    const { rerender } = render(<ThinkingLogo />)
    expect(screen.getByText("Thinking…")).toBeInTheDocument()
    expect(pulse()).toBeNull()

    rerender(<ThinkingLogo captioned={false} />)
    expect(screen.queryByText("Thinking…")).toBeNull()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeInTheDocument()
  })
})
