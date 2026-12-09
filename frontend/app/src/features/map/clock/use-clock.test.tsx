import { act, renderHook } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { Axis } from "./axis"
import { useClock } from "./use-clock"

const H = 3_600_000
const T0 = Date.UTC(2013, 0, 1)

function axisAt(offsetH: number, count: number): Axis {
  const snapshots = Array.from({ length: count }, (_, k) => T0 + (offsetH + 2 * k) * H)
  return {
    datetime: true,
    snapshots,
    start: snapshots[0]!,
    end: snapshots[count - 1]! + 2 * H,
    buckets: { M: [], W: [], D: [] },
    offered: ["all", "snapshot"],
  }
}

afterEach(() => vi.useRealTimers())

describe("useClock", () => {
  const axes = { a: axisAt(0, 3), b: axisAt(1, 3) }

  it("resolves each layer's time from the live value", () => {
    const { result } = renderHook(() =>
      useClock({ axes, value: { step: "snapshot", at: T0 + 2 * H }, onValue: () => {} }),
    )
    expect(result.current.times.a!.shown).toBe(T0 + 2 * H)
    expect(result.current.times.b!.shown).toBe(T0 + H)
  })

  it("keeps a scrub local and hands only the commit to the tab field", () => {
    const onValue = vi.fn()
    const { result } = renderHook(() =>
      useClock({ axes, value: { step: "snapshot", at: T0 }, onValue }),
    )
    act(() => result.current.setLive({ step: "snapshot", at: T0 + 4 * H }))
    expect(result.current.times.a!.shown).toBe(T0 + 4 * H)
    expect(onValue).not.toHaveBeenCalled()
    act(() => result.current.commit({ step: "snapshot", at: T0 + 4 * H }))
    expect(onValue).toHaveBeenCalledWith({ step: "snapshot", at: T0 + 4 * H })
  })

  it("plays through the merged buckets every 500 ms and commits at the end", () => {
    vi.useFakeTimers()
    const onValue = vi.fn()
    const { result } = renderHook(() =>
      useClock({ axes, value: { step: "snapshot", at: T0 + 3 * H }, onValue }),
    )
    act(() => result.current.setPlaying(true))
    act(() => void vi.advanceTimersByTime(500))
    expect(result.current.live.at).toBe(T0 + 4 * H)
    act(() => void vi.advanceTimersByTime(500))
    expect(result.current.live.at).toBe(T0 + 5 * H)
    expect(result.current.playing).toBe(false)
    expect(onValue).toHaveBeenCalledWith({ step: "snapshot", at: T0 + 5 * H })
  })
})
