/** The shared async wait that `setup.ts` configures for every test. */
import { render, screen } from "@testing-library/react"
import { useEffect, useState } from "react"
import { expect, it } from "vitest"

function LateHeading() {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setShown(true), 1500)
    return () => clearTimeout(timer)
  }, [])
  return shown ? <h1>Inbox</h1> : null
}

it("waits for a render slower than the library's 1s default", async () => {
  render(<LateHeading />)
  expect(await screen.findByRole("heading", { name: "Inbox" })).toBeInTheDocument()
})
