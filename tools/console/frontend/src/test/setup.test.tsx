import { render, screen } from "@testing-library/react"
import { useEffect, useState } from "react"
import { expect, it } from "vitest"

function SlowToLoad() {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), 1500)
    return () => clearTimeout(timer)
  }, [])
  return <p>{ready ? "ready" : "loading"}</p>
}

it("waits past the library's 1 s default for content that loads slowly", async () => {
  render(<SlowToLoad />)
  expect(await screen.findByText("ready")).toBeInTheDocument()
})
