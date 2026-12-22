import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { Legend } from "./Legend"

const format = (v: number, unit: string) => `${v} ${unit}`
const ladder = {
  circles: [
    { value: 900, radiusPx: 36 },
    { value: 200, radiusPx: 18 },
  ],
  line: { value: 500, widthPx: 8 },
  split: false,
  unit: "MW",
  maxRadiusPx: 36,
  format,
}
const swatches = [
  { id: "wind", color: "#111111", label: "Wind" },
  { id: "solar", color: "#222222", label: "Solar", hidden: true },
]

describe("Legend", () => {
  it("renders the name, unit, note and swatches with their colours", () => {
    const { container } = render(
      <Legend name="Supply" unit="MW" note="showing 2030" swatches={swatches} />,
    )
    expect(screen.getByText("Supply")).toBeInTheDocument()
    expect(screen.getByText("MW")).toBeInTheDocument()
    expect(screen.getByText("showing 2030")).toBeInTheDocument()
    expect(screen.getByText("Wind")).toBeInTheDocument()
    const colours = [...container.querySelectorAll<HTMLElement>("[data-slot=swatch]")].map((s) =>
      s.style.getPropertyValue("--swatch"),
    )
    expect(colours).toEqual(["#111111", "#222222"])
  })

  it("toggles a row by id and marks the hidden one", async () => {
    const onToggle = vi.fn()
    render(<Legend name="Supply" swatches={swatches} onToggle={onToggle} />)
    await userEvent.click(screen.getByRole("button", { name: "Wind" }))
    expect(onToggle).toHaveBeenCalledWith("wind")
    expect(screen.getByRole("button", { name: "Solar" })).toHaveAttribute("aria-pressed", "false")
    expect(screen.getByRole("button", { name: "Wind" })).toHaveAttribute("aria-pressed", "true")
  })

  it("renders plain rows without onToggle", () => {
    render(<Legend name="Supply" swatches={swatches} />)
    expect(screen.queryByRole("button")).toBeNull()
  })

  it("shows +N more past the cap", () => {
    const many = Array.from({ length: 13 }, (_, i) => ({
      id: `c${i}`,
      color: "#000000",
      label: `Carrier ${i}`,
    }))
    render(<Legend name="Supply" swatches={many} onToggle={vi.fn()} cap={12} />)
    expect(screen.getByText("Carrier 11")).toBeInTheDocument()
    expect(screen.queryByText("Carrier 12")).not.toBeInTheDocument()
    expect(screen.getByText("+1 more").closest("button")).toBeNull()
  })

  it("renders band pieces", () => {
    render(<Legend name="Load" bands={[{ id: "a", color: "#abcdef", label: "0 to 10" }]} />)
    expect(screen.getByText("0 to 10")).toBeInTheDocument()
  })

  it("renders a ramp with its low and high ends", () => {
    const { container } = render(
      <Legend
        name="Voltage"
        ramps={[
          {
            label: "Voltage",
            unit: "kV",
            gradient: "linear-gradient(90deg, red, blue)",
            low: "110 kV",
            high: "380 kV",
          },
        ]}
      />,
    )
    const bar = container.querySelector("[data-slot=colorbar-gradient]") as HTMLElement
    expect(bar.style.getPropertyValue("--ramp")).toContain("linear-gradient")
    expect(screen.getByText("110 kV")).toBeInTheDocument()
    expect(screen.getByText("380 kV")).toBeInTheDocument()
  })

  it("renders the ladder's reference labels", () => {
    render(<Legend name="Supply" ladder={ladder} />)
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("500 MW")).toBeInTheDocument()
  })

  it("renders swatches, a ramp, a ladder and the hint together", () => {
    render(
      <Legend
        name="Supply"
        swatches={swatches}
        ramps={[{ label: "Capacity", unit: "MW", gradient: "red", low: "0 MW", high: "12 GW" }]}
        ladder={ladder}
        hint="Click to hide"
      />,
    )
    expect(screen.getByText("Wind")).toBeInTheDocument()
    expect(screen.getByText("12 GW")).toBeInTheDocument()
    expect(screen.getByText("900 MW")).toBeInTheDocument()
    expect(screen.getByText("Click to hide")).toBeInTheDocument()
    expect(screen.getByRole("separator")).toBeInTheDocument()
  })

  it("rules the ladder off from the title even without swatch rows", () => {
    render(<Legend name="Supply" unit="MW" ladder={ladder} />)
    expect(screen.getByRole("separator")).toBeInTheDocument()
  })

  it("draws compact rows and a ramp with rounded, borderless swatches", () => {
    const { container } = render(
      <Legend
        name="Load"
        compact
        swatches={swatches}
        ramps={[{ gradient: "linear-gradient(90deg, red, blue)", low: "0", high: "1" }]}
      />,
    )
    const [square] = container.querySelectorAll<HTMLElement>("[data-slot=swatch]")
    expect(square).toHaveClass("rounded-sm")
    expect(square).not.toHaveClass("border")
    expect(square.parentElement).not.toHaveClass("px-1")
    expect(square.parentElement?.parentElement).toHaveClass("gap-0.5")
    const bar = container.querySelector("[data-slot=colorbar-gradient]") as HTMLElement
    expect(bar).toHaveClass("rounded-sm")
    expect(bar).not.toHaveClass("border")
    expect(bar.style.getPropertyValue("--ramp")).toContain("linear-gradient")
  })

  it("renders nothing when empty", () => {
    const { container } = render(<Legend name="" />)
    expect(container.firstChild).toBeNull()
  })
})
