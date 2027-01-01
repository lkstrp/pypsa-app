import { useState } from "react"
import { fireEvent, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { Slider } from "./slider"

const onValueChange = vi.fn()

function Host({ valueText }: { valueText?: string }) {
  const [value, setValue] = useState(3)
  return (
    <Slider
      aria-label="Time"
      valueText={valueText}
      min={0}
      max={11}
      value={value}
      onValueChange={(v) => {
        onValueChange(v)
        setValue(v as number)
      }}
    />
  )
}

afterEach(() => onValueChange.mockReset())

describe("Slider", () => {
  it("names the input and the group, and speaks valueText", () => {
    render(<Host valueText="Apr 2030" />)
    expect(screen.getByRole("group", { name: "Time" })).toBeInTheDocument()
    expect(screen.getByRole("slider", { name: "Time" })).toHaveAttribute(
      "aria-valuetext",
      "Apr 2030",
    )
  })

  it("a plain arrow moves one step", () => {
    render(<Host />)
    fireEvent.keyDown(screen.getByRole("slider"), { key: "ArrowRight" })
    expect(onValueChange.mock.calls).toEqual([[4]])
  })

  it.each(["ctrlKey", "altKey", "metaKey"])(
    "leaves an arrow with %s to the window's shortcuts and stays put",
    (modifier) => {
      const seen: boolean[] = []
      const shortcuts = (e: KeyboardEvent) => seen.push(e.defaultPrevented)
      window.addEventListener("keydown", shortcuts)
      try {
        render(<Host />)
        const input = screen.getByRole("slider")
        const goesOn = fireEvent.keyDown(input, { key: "ArrowRight", [modifier]: true })
        expect(seen).toEqual([false])
        // Prevented in the end, or the browser's own range input would move.
        expect(goesOn).toBe(false)
        expect(onValueChange).not.toHaveBeenCalled()

        fireEvent.keyDown(input, { key: "ArrowRight" })
        expect(onValueChange.mock.calls).toEqual([[4]])
      } finally {
        window.removeEventListener("keydown", shortcuts)
      }
    },
  )
})
