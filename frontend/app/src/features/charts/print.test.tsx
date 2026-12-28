/** The print action opens every gate and prints only once the charts behind them are drawn. */
import { Activity, useState } from "react"
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { fixture } from "@/test/fixtures/charts/test-fixtures"
import { stubIntersection } from "@/test/intersection"
import { clickToastAction, renderApp, stubFetch, toasts } from "@/test/query-harness"
import { ChartGate, ChartView, PrintButton } from "./index"

const print = vi.fn()

beforeEach(() => {
  stubIntersection()
  vi.stubGlobal("print", print)
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.clearAllMocks()
})

function Page({ children }: { children?: React.ReactNode }) {
  return (
    <>
      <PrintButton />
      <ShortcutHost />
      {children}
    </>
  )
}

const pressPrint = () =>
  fireEvent.keyDown(window, { key: "p", ...(isMac ? { metaKey: true } : { ctrlKey: true }) })

it("prints once the charts behind closed gates are drawn", async () => {
  const http = stubFetch()
  const rendered = fixture("statistics.bar")
  let answer = () => {}
  const answered = new Promise<void>((resolve) => (answer = resolve))
  http.route("/api/v1/charts/render", async () => {
    await answered
    return rendered
  })
  const { container } = renderApp(
    <Page>
      <ChartGate>
        <ChartView projectId="p" definition={rendered.definition} />
      </ChartGate>
    </Page>,
    { stub: http },
  )
  expect(container.querySelector("[data-drawing]")).toBeNull()

  pressPrint()
  await waitFor(() => expect(container.querySelector("[data-drawing]")).not.toBeNull())
  expect(toasts()).toMatchObject([{ kind: "info" }])
  // A second press while waiting prints no second time.
  pressPrint()
  await new Promise((resolve) => setTimeout(resolve, 250))
  expect(print).not.toHaveBeenCalled()

  answer()
  await waitFor(() => expect(print).toHaveBeenCalledTimes(1))
  expect(container.querySelector("[data-drawing]")).toBeNull()
})

it("prints at once with nothing left to draw", () => {
  render(<Page />)
  pressPrint()
  expect(print).toHaveBeenCalledTimes(1)
  expect(toasts()).toEqual([])
})

it("prints from its button", () => {
  render(<Page />)
  fireEvent.click(screen.getByRole("button", { name: "Print" }))
  expect(print).toHaveBeenCalledTimes(1)
})

it("offers to print once drawn when the browser's own print catches a chart loading", async () => {
  const http = stubFetch()
  const rendered = fixture("statistics.bar")
  let answer = () => {}
  const answered = new Promise<void>((resolve) => (answer = resolve))
  http.route("/api/v1/charts/render", async () => {
    await answered
    return rendered
  })
  const { container } = renderApp(
    <Page>
      <ChartGate>
        <ChartView projectId="p" definition={rendered.definition} />
      </ChartGate>
    </Page>,
    { stub: http },
  )

  act(() => void window.dispatchEvent(new Event("beforeprint")))
  expect(toasts()).toMatchObject([{ kind: "info", action: "Print once drawn" }])
  clickToastAction()
  expect(print).not.toHaveBeenCalled()
  answer()
  await waitFor(() => expect(print).toHaveBeenCalledTimes(1))

  act(() => void window.dispatchEvent(new Event("beforeprint")))
  expect(container.querySelector("[data-drawing]")).toBeNull()
  expect(toasts().filter((t) => t.action)).toHaveLength(1)
})

it("does not print once the page that asked has gone", async () => {
  const http = stubFetch()
  http.route("/api/v1/charts/render", () => new Promise(() => {}))
  const { unmount } = renderApp(
    <Page>
      <ChartView projectId="p" definition={fixture("statistics.bar").definition} />
    </Page>,
    { stub: http },
  )
  pressPrint()
  expect(toasts()).toMatchObject([{ kind: "info" }])
  unmount()
  await new Promise((resolve) => setTimeout(resolve, 250))
  expect(print).not.toHaveBeenCalled()
})

it("does not wait for a chart in a hidden pane", async () => {
  const http = stubFetch()
  const rendered = fixture("statistics.bar")
  http.route("/api/v1/charts/render", () => rendered)
  function Pane() {
    const [hidden, setHidden] = useState(false)
    return (
      <>
        <button onClick={() => setHidden(true)}>hide</button>
        <Activity mode={hidden ? "hidden" : "visible"}>
          <ChartView projectId="p" definition={rendered.definition} />
        </Activity>
      </>
    )
  }
  const { container } = renderApp(
    <Page>
      <Pane />
    </Page>,
    { stub: http },
  )
  await waitFor(() => expect(container.querySelector("[data-drawing]")).toBeNull())
  fireEvent.click(screen.getByText("hide"))
  expect(container.querySelector("[data-drawing]")).not.toBeNull()

  pressPrint()
  expect(print).toHaveBeenCalledTimes(1)
  expect(toasts()).toEqual([])
})
