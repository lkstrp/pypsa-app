import { render, screen } from "@testing-library/react"
import { useEffect, useState } from "react"
import { expect, it } from "vitest"

function LateHeading() {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setShown(true), 1500)
    return () => clearTimeout(timer)
  }, [])
  return shown ? <h1>Late</h1> : null
}

it("waits longer than the library's 1s default for an element to appear", async () => {
  render(<LateHeading />)
  expect(await screen.findByRole("heading", { name: "Late" })).toBeInTheDocument()
})
