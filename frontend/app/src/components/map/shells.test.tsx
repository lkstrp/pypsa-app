import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { HoverShell } from "./shells"

describe("HoverShell width cap", () => {
  it.each([10, 300])("keeps the caller's max-w-64 cap at x=%i", (x) => {
    render(
      <HoverShell
        x={x}
        y={10}
        frame={{ width: 1200, height: 800 }}
        className="max-w-64"
        maxWidth={256}
      >
        long network name
      </HoverShell>,
    )
    const card = screen.getByTestId("map-hover")
    expect(card).toHaveClass("max-w-64")
    // An inline max-width beats the class.
    expect(parseFloat(card.style.maxWidth)).toBeLessThanOrEqual(256)
  })
})
