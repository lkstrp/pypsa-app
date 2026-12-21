import { useRef } from "react"
import { fireEvent, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { TabProvider } from "./TabProvider"
import { useKeptScroll } from "./use-kept-scroll"
import { seedTabs } from "./layout/test-support"
import type { TabDescriptor } from "./kinds"

const net = (path: string): TabDescriptor => ({ kind: "network", path, projectId: "p1" })

function Pane({ label }: { label: string }) {
  const ref = useRef<HTMLDivElement>(null)
  useKeptScroll(ref)
  return <div ref={ref} data-testid={label} />
}

function Tab({ desc }: { desc: TabDescriptor }) {
  return (
    <TabProvider groupId="g1" desc={desc}>
      <Pane label={desc.kind === "network" ? desc.path : "x"} />
    </TabProvider>
  )
}

const scrollTo = (el: HTMLElement, top: number) => {
  el.scrollTop = top
  fireEvent.scroll(el)
}

describe("useKeptScroll", () => {
  beforeEach(() => {
    seedTabs([net("a"), net("b")])
    Object.defineProperty(HTMLElement.prototype, "scrollHeight", {
      configurable: true,
      value: 2000,
    })
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, value: 500 })
  })
  afterEach(() => {
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).scrollHeight
    delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientHeight
  })

  it("returns a hidden tab to its scroll position when shown again", () => {
    const first = render(<Tab desc={net("a")} />)
    scrollTo(screen.getByTestId("a"), 340)
    first.unmount()
    render(<Tab desc={net("a")} />)
    expect(screen.getByTestId("a").scrollTop).toBe(340)
  })

  it("keeps a separate position per tab", () => {
    const a = render(<Tab desc={net("a")} />)
    scrollTo(screen.getByTestId("a"), 120)
    a.unmount()
    const b = render(<Tab desc={net("b")} />)
    expect(screen.getByTestId("b").scrollTop).toBe(0)
    scrollTo(screen.getByTestId("b"), 777)
    b.unmount()
    render(<Tab desc={net("a")} />)
    expect(screen.getByTestId("a").scrollTop).toBe(120)
  })
})
