/** `ChartGate` mounts its children once the placeholder nears its pane, or when the page prints. */
import { act, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { fixture } from "@/test/fixtures/charts/test-fixtures"
import { stubIntersection, stylePanes } from "@/test/intersection"
import { renderApp, stubFetch } from "@/test/query-harness"
import { ChartGate, ChartView } from "./index"

let io: ReturnType<typeof stubIntersection>
let unstyle: () => void

beforeEach(() => {
  io = stubIntersection()
  unstyle = stylePanes()
})

afterEach(() => {
  unstyle()
  vi.unstubAllGlobals()
})

const placeholders = () => document.querySelectorAll("[data-slot='skeleton']")

describe("ChartGate", () => {
  it("holds a still placeholder of the chart's height until it intersects", () => {
    render(
      <ChartGate>
        <p>drawn</p>
      </ChartGate>,
    )

    expect(screen.queryByText("drawn")).toBeNull()
    expect(placeholders()[0]).toHaveStyle({ "--pending-height": "360px" })
    expect(placeholders()[0]).not.toHaveClass("animate-pulse")

    io.leave()
    expect(screen.queryByText("drawn")).toBeNull()

    io.enter()
    expect(screen.getByText("drawn")).toBeInTheDocument()
    expect(placeholders()).toHaveLength(0)
  })

  it("stays open after leaving and observes no longer", () => {
    render(
      <ChartGate>
        <p>drawn</p>
      </ChartGate>,
    )
    io.enter()
    io.leave()

    expect(screen.getByText("drawn")).toBeInTheDocument()
    expect(io.observers.size).toBe(0)
  })

  it("renders its children without a wrapper once open", () => {
    const { container } = render(
      <ChartGate>
        <p>drawn</p>
      </ChartGate>,
    )
    io.enter()

    expect(container.innerHTML).toBe("<p>drawn</p>")
  })

  it("is rooted at the nearest scrolling ancestor, 600px above and below it", () => {
    render(
      <div data-testid="outer" className="overflow-y-scroll">
        <div data-testid="pane" className="overflow-y-auto">
          <div className="overflow-y-hidden">
            <ChartGate>
              <p>drawn</p>
            </ChartGate>
          </div>
        </div>
      </div>,
    )

    const [observer] = io.observers
    expect(observer!.options.root).toBe(screen.getByTestId("pane"))
    expect(observer!.options.rootMargin).toBe("600px 0px")
  })

  it("is rooted at the viewport when nothing above it scrolls", () => {
    render(
      <ChartGate>
        <p>drawn</p>
      </ChartGate>,
    )

    const [observer] = io.observers
    expect(observer!.options.root).toBeNull()
  })

  it("mounts every gate before beforeprint returns", () => {
    render(
      <>
        {["one", "two", "three"].map((name) => (
          <ChartGate key={name}>
            <p>{name}</p>
          </ChartGate>
        ))}
      </>,
    )

    let atReturn = ""
    const read = () => (atReturn = document.body.textContent ?? "")
    window.addEventListener("beforeprint", read)
    // Outside `act`, which would flush the updates itself and hide a missing `flushSync`.
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", false)
    window.dispatchEvent(new Event("beforeprint"))
    window.removeEventListener("beforeprint", read)

    expect(atReturn).toBe("onetwothree")
    expect(io.observers.size).toBe(0)
  })

  it("holds a chart drawn before at its drawn height, and still waits for the pane", async () => {
    const resized = new Set<(height: number) => void>()
    vi.stubGlobal(
      "ResizeObserver",
      class {
        deliver: (height: number) => void
        constructor(
          deliver: (entries: { contentRect: { width: number; height: number } }[]) => void,
        ) {
          this.deliver = (height) => deliver([{ contentRect: { width: 720, height } }])
        }
        observe() {
          resized.add(this.deliver)
        }
        disconnect() {
          resized.delete(this.deliver)
        }
      },
    )
    const resize = (height: number) => act(() => resized.forEach((deliver) => deliver(height)))
    const rendered = fixture("statistics.bar")
    const open = (keep: string, answer: () => unknown) => {
      const http = stubFetch()
      http.route("/api/v1/charts/render", answer)
      return renderApp(
        <ChartGate keep={keep}>
          <ChartView projectId="p" definition={rendered.definition} />
        </ChartGate>,
        { stub: http },
      )
    }
    const drawing = () => document.querySelector("[data-drawing]")

    const first = open("r1:a", () => rendered)
    io.enter()
    await waitFor(() => expect(drawing()).toBeNull())
    resize(720)
    // A hidden pane collapses the chart, which is not its height.
    resize(0)
    first.unmount()

    const other = open("r1:b", () => rendered)
    expect(placeholders()[0]).toHaveStyle({ "--pending-height": "360px" })
    other.unmount()

    const loading = open("r1:a", () => new Promise(() => {}))
    expect(drawing()).toBeNull()
    expect(placeholders()[0]).toHaveStyle({ "--pending-height": "720px" })
    io.enter()
    expect(drawing()).not.toBeNull()
    // The loading box is not the chart's height either.
    resize(360)
    loading.unmount()

    open("r1:a", () => rendered)
    expect(placeholders()[0]).toHaveStyle({ "--pending-height": "720px" })
  })

  it("drops its observer and listener on unmount", () => {
    const removed = vi.spyOn(window, "removeEventListener")
    const { unmount } = render(
      <ChartGate>
        <p>drawn</p>
      </ChartGate>,
    )
    unmount()

    expect(io.observers.size).toBe(0)
    expect(removed).toHaveBeenCalledWith("beforeprint", expect.any(Function))
    removed.mockRestore()
  })
})
