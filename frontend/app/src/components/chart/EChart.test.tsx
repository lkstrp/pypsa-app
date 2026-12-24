import { render, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { EChart, type EChartsOption } from "./EChart"

const setOption = vi.fn()
const dispose = vi.fn()
const resize = vi.fn()
const size = { height: 0 }
const init = vi.fn(() => ({
  setOption,
  dispose,
  resize,
  getWidth: () => 0,
  getHeight: () => size.height,
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))

vi.mock("echarts", () => ({ init }))

afterEach(() => {
  vi.clearAllMocks()
})

describe("EChart", () => {
  it("mounts, loads echarts and hands the live instance to onInit", async () => {
    const onInit = vi.fn()
    render(<EChart dataKey="k" option={{ series: [] }} onInit={onInit} />)

    await waitFor(() => expect(init).toHaveBeenCalled())
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))
    await waitFor(() =>
      expect(setOption).toHaveBeenCalledWith(
        expect.objectContaining({ aria: { enabled: true }, animationDuration: 0, series: [] }),
        true,
      ),
    )
  })

  it("inits without a theme name: the option carries its own colours", async () => {
    render(<EChart dataKey="k" option={{ series: [] }} />)

    await waitFor(() => expect(init).toHaveBeenCalled())
    expect(init).toHaveBeenCalledWith(expect.any(HTMLDivElement))
    expect(init.mock.calls[0]).toHaveLength(1)
  })

  it("enables the aria text alternative by default", async () => {
    render(<EChart dataKey="k" option={{ series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls[0] as [Record<string, unknown>]
    expect(applied.aria).toEqual({ enabled: true })
  })

  it("lets an option carrying its own aria win over the default", async () => {
    const aria = { enabled: true, label: { description: "Installed capacity by carrier" } }
    render(<EChart dataKey="k" option={{ aria, series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls[0] as [Record<string, unknown>]
    expect(applied.aria).toEqual(aria)
  })

  it("passes the option through untouched, title included", async () => {
    render(<EChart dataKey="k" option={{ title: { text: "kept" }, series: [] }} />)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const [applied] = setOption.mock.calls[0] as [Record<string, unknown>]
    expect(applied.title).toEqual({ text: "kept" })
  })

  it("tells onInit the instance is gone on unmount", async () => {
    const onInit = vi.fn()
    const { unmount } = render(<EChart dataKey="k" option={{ series: [] }} onInit={onInit} />)
    await waitFor(() => expect(onInit).toHaveBeenCalledWith(expect.objectContaining({ setOption })))

    unmount()

    expect(dispose).toHaveBeenCalled()
    expect(onInit).toHaveBeenLastCalledWith(null)
  })

  it("runs afterRender only after setOption has applied the option", async () => {
    const calls: string[] = []
    setOption.mockImplementation(() => calls.push("setOption"))
    const afterRender = vi.fn(() => {
      calls.push("afterRender")
      return () => {}
    })
    render(<EChart dataKey="k" option={{ series: [] }} afterRender={afterRender} />)

    await waitFor(() =>
      expect(afterRender).toHaveBeenCalledWith(expect.objectContaining({ setOption })),
    )
    expect(calls).toContain("setOption")
    expect(calls.indexOf("afterRender")).toBe(calls.length - 1)
  })

  it("runs afterRender again on an option change, the previous dispose first", async () => {
    const calls: string[] = []
    const afterRender = vi.fn(() => {
      const n = afterRender.mock.calls.length
      calls.push(`hook${n}`)
      return () => calls.push(`dispose${n}`)
    })
    const { rerender } = render(
      <EChart dataKey="k" option={{ series: [] }} afterRender={afterRender} />,
    )
    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

    rerender(
      <EChart dataKey="k" option={{ series: [{ type: "line" }] }} afterRender={afterRender} />,
    )

    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(2))
    expect(calls).toEqual(["hook1", "dispose1", "hook2"])
  })

  it("runs the dispose and then the hook again on a resize", async () => {
    const calls: string[] = []
    const afterRender = vi.fn(() => {
      const n = afterRender.mock.calls.length
      calls.push(`hook${n}`)
      return () => calls.push(`dispose${n}`)
    })
    let fire: () => void = () => {}
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: () => void) {
          fire = cb
        }
        observe() {}
        disconnect() {}
      },
    )
    try {
      render(<EChart dataKey="k" option={{ series: [] }} afterRender={afterRender} />)
      await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

      fire()
      expect(resize).not.toHaveBeenCalled()

      size.height = 100
      fire()

      expect(resize).toHaveBeenCalled()
      expect(calls).toEqual(["hook1", "dispose1", "hook2"])
    } finally {
      size.height = 0
      vi.unstubAllGlobals()
    }
  })

  it("runs the last dispose on unmount, before the chart is disposed", async () => {
    const calls: string[] = []
    dispose.mockImplementation(() => calls.push("chart.dispose"))
    const afterRender = vi.fn(() => () => calls.push("dispose"))
    const { unmount } = render(
      <EChart dataKey="k" option={{ series: [] }} afterRender={afterRender} />,
    )
    await waitFor(() => expect(afterRender).toHaveBeenCalledTimes(1))

    unmount()

    expect(calls).toEqual(["dispose", "chart.dispose"])
  })

  it("no longer takes onOptionSet", () => {
    // @ts-expect-error onOptionSet was replaced by afterRender
    render(<EChart dataKey="k" option={{ series: [] }} onOptionSet={() => {}} />)
  })

  describe("motion", () => {
    // The calls that replace the option, a merge after them only restores animation for interactions.
    const replaced = () => setOption.mock.calls.filter(([, notMerge]) => notMerge === true)
    const lastApplied = () => replaced().at(-1)![0] as Record<string, unknown>
    const calls = () => replaced().length

    afterEach(() => {
      vi.unstubAllGlobals()
    })

    async function painted(option: EChartsOption = { series: [] }) {
      const view = render(<EChart dataKey="a" option={option} />)
      await waitFor(() => expect(setOption).toHaveBeenCalled())
      return view
    }

    const SNAP = { animationDuration: 0, animationDurationUpdate: 0 }

    it("asks for no duration on the first paint, then restores it", async () => {
      await painted({ series: [{ type: "bar" }] })
      expect(lastApplied()).toMatchObject({ ...SNAP, series: [SNAP] })
      const tween = { animationDuration: 700, animationDurationUpdate: 700 }
      expect(setOption.mock.calls.at(-1)![0]).toMatchObject({ ...tween, series: [tween] })
    })

    it("asks for the 700 ms ease-out tween when the data key changes", async () => {
      const { rerender } = await painted()
      const before = calls()

      rerender(<EChart dataKey="b" option={{ series: [{ type: "bar" }] }} />)

      await waitFor(() => expect(calls()).toBe(before + 1))
      expect(lastApplied()).toMatchObject({
        animation: true,
        animationDuration: 700,
        animationDurationUpdate: 700,
      })
      const easing = lastApplied().animationEasingUpdate as (t: number) => number
      expect(easing(0)).toBe(0)
      expect(easing(1)).toBe(1)
      expect(easing(0.5)).toBeGreaterThan(0.5)
      expect(lastApplied().animationEasing).toBe(easing)
    })

    it("asks for no duration when the option changes under the same data key", async () => {
      const { rerender } = await painted()
      const before = calls()

      rerender(<EChart dataKey="a" option={{ series: [{ type: "line" }] }} />)

      await waitFor(() => expect(calls()).toBe(before + 1))
      expect(lastApplied()).toMatchObject(SNAP)
    })

    it("snaps a data key change under reduced motion", async () => {
      vi.stubGlobal("matchMedia", () => ({
        matches: true,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }))
      const { rerender } = await painted()
      const before = calls()

      rerender(<EChart dataKey="b" option={{ series: [{ type: "bar" }] }} />)

      await waitFor(() => expect(calls()).toBe(before + 1))
      expect(lastApplied().animation).toBe(false)
    })

    it("lets a definition's own animation: false win on an update", async () => {
      const { rerender } = await painted()
      const before = calls()

      rerender(<EChart dataKey="b" option={{ animation: false, series: [] }} />)

      await waitFor(() => expect(calls()).toBe(before + 1))
      expect(setOption.mock.calls.at(-1)![0].animation).toBe(false)
    })

    it("keeps a series' own animation: false", async () => {
      await painted({ series: [{ type: "heatmap", animation: false }, { type: "bar" }] })
      for (const [option] of setOption.mock.calls)
        expect(option.series).toMatchObject([{ animation: false }, { animation: true }])
    })

    it("never lets an option animate the first paint", async () => {
      await painted({ animationDuration: 300, series: [] })
      expect(lastApplied()).toMatchObject(SNAP)
    })

    it("keeps one chart instance across a data key change", async () => {
      const { rerender } = await painted()
      rerender(<EChart dataKey="b" option={{ series: [{ type: "bar" }] }} />)
      await waitFor(() => expect(lastApplied().animationDuration).toBe(700))

      expect(init).toHaveBeenCalledTimes(1)
      expect(dispose).not.toHaveBeenCalled()
    })
  })
})
