import { screen } from "@testing-library/react"
import { expect, it } from "vitest"

it("waits past the library's 1s default for late content", async () => {
  const late = document.createElement("p")
  late.textContent = "late"
  const timer = setTimeout(() => document.body.append(late), 1500)
  try {
    expect(await screen.findByText("late")).toBeInTheDocument()
  } finally {
    clearTimeout(timer)
    late.remove()
  }
})
