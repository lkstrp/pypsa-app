/**
 * The tab clock's state: the merged axis of the visible layers, the live
 * (scrubbing) value that follows the committed tab field, playback, and
 * each layer's resolved time.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { bucketStarts, type Axis } from "./axis"
import { layerTime, mergeAxes, type ClockValue } from "./clock"
import type { LayerTime } from "../layers/contract"

const PLAY_INTERVAL_MS = 500

export interface UseClock {
  merged: Axis | null
  live: ClockValue
  setLive(v: ClockValue): void
  commit(v: ClockValue): void
  playing: boolean
  setPlaying(p: boolean): void
  times: Record<string, LayerTime>
}

export function useClock(props: {
  /** The axes of the visible time-varying layers, by layer id. */
  axes: Record<string, Axis>
  /** The committed clock, from the tab field. */
  value: ClockValue
  onValue(v: ClockValue): void
}): UseClock {
  const { axes, value, onValue } = props
  const merged = useMemo(() => mergeAxes(Object.values(axes)), [axes])

  const [live, setLive] = useState<ClockValue>(value)
  useEffect(() => {
    setLive({ step: value.step, at: value.at })
  }, [value.step, value.at])

  const [playing, setPlaying] = useState(false)

  const onValueRef = useRef(onValue)
  onValueRef.current = onValue
  const liveRef = useRef(live)
  liveRef.current = live

  const commit = useCallback((v: ClockValue) => {
    setLive(v)
    onValueRef.current(v)
  }, [])

  useEffect(() => {
    if (!playing || !merged) return
    const id = setInterval(() => {
      const cur = liveRef.current
      if (cur.step === "all") {
        setPlaying(false)
        return
      }
      const starts = bucketStarts(merged, cur.step)
      const next = starts.find((s) => cur.at === null || s > cur.at)
      if (next === undefined) {
        setPlaying(false)
        return
      }
      const v: ClockValue = { step: cur.step, at: next }
      liveRef.current = v
      setLive(v)
      if (next === starts[starts.length - 1]) {
        setPlaying(false)
        onValueRef.current(v)
      }
    }, PLAY_INTERVAL_MS)
    return () => clearInterval(id)
  }, [playing, merged])

  const times = useMemo(() => {
    const out: Record<string, LayerTime> = {}
    if (!merged) return out
    for (const [id, axis] of Object.entries(axes)) out[id] = layerTime(axis, live, merged)
    return out
  }, [axes, live, merged])

  return { merged, live, setLive, commit, playing, setPlaying, times }
}
