import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { TERMS } from "@/lib/terms"
import { Term } from "./Term"

describe("Term", () => {
  it("is focusable and describes itself with the explanation", () => {
    render(<Term term="pass^k" />)
    const trigger = screen.getByText("pass^k")
    expect(trigger).toHaveAttribute("tabindex", "0")
    const describedBy = trigger.getAttribute("aria-describedby")
    expect(describedBy).toBeTruthy()
    const tip = document.getElementById(describedBy!)
    expect(tip).toHaveTextContent(TERMS["pass^k"])
  })

  it("opens the explanation outside its container on hover", async () => {
    const { container } = render(
      <div className="overflow-x-auto">
        <Term term="tier" />
      </div>,
    )
    fireEvent.pointerEnter(screen.getByText("tier"), { pointerType: "mouse" })
    fireEvent.mouseEnter(screen.getByText("tier"))
    const tip = await screen.findByText(TERMS.tier, { selector: "[data-slot=tooltip-content]" })
    expect(container).not.toContainElement(tip)
  })

  it("shows custom children as the label", () => {
    render(<Term term="tier">Tiers</Term>)
    expect(screen.getByText("Tiers")).toBeInTheDocument()
  })

  it("has an explanation for every glossary term", () => {
    for (const key of ["tier", "pass^k", "A/A", "sim-error", "infra", "budget", "caps", "stops at", "k", "interval"]) {
      expect(TERMS[key as keyof typeof TERMS]).toBeTruthy()
    }
  })
})
