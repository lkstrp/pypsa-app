/**
 * The one ECharts mount every chart goes through: loads the full build lazily and applies the option as given.
 */
import { useEffect, useRef, useState } from "react"
import type { ECharts, EChartsOption as FullEChartsOption } from "echarts"
import { MOTION } from "@/lib/chart-style"
import { useReducedMotion } from "@/lib/hooks/use-reduced-motion"
import { trackHoverRow } from "./hover-row"
import { loadEcharts, type EchartsModule } from "./load-echarts"

export type EChartsOption = FullEChartsOption

const TWEEN = {
  animation: true,
  animationDuration: MOTION.update.durationMs,
  animationDurationUpdate: MOTION.update.durationMs,
  animationEasing: MOTION.update.easing,
  animationEasingUpdate: MOTION.update.easing,
}
type Motion = Partial<Record<keyof typeof TWEEN, unknown>>
/** ECharts stores label layouts only while animation is on, so a snap keeps it on and takes no time. */
const SNAP: Motion = {
  animationDuration: MOTION.snapMs,
  animationDurationUpdate: MOTION.snapMs,
}
const OFF: Motion = { animation: false }

const seriesOf = (option: EChartsOption) => [option.series ?? []].flat()

/**
 * The motion fields of `option` and of each of its series, which `setOption` merges by index. ECharts' own series
 * defaults beat the root, so every series states them.
 */
function motionOf(option: EChartsOption, override: Motion = {}): EChartsOption {
  const fields = (own: Motion, base: Motion): Motion => ({
    animation: own.animation ?? base.animation,
    animationDuration: own.animationDuration ?? base.animationDuration,
    animationDurationUpdate: own.animationDurationUpdate ?? base.animationDurationUpdate,
    animationEasing: own.animationEasing ?? base.animationEasing,
    animationEasingUpdate: own.animationEasingUpdate ?? base.animationEasingUpdate,
  })
  const root = fields(option as Motion, TWEEN)
  return {
    ...root,
    ...override,
    series: seriesOf(option).map((s) => ({
      ...fields(s as Motion, root),
      ...override,
      ...(s.type === "line" && {
        animationThreshold: s.animationThreshold ?? MOTION.maxLinePoints,
      }),
    })),
  } as EChartsOption
}

/** `option` with its motion filled in, `override` wins over the option's own. */
function withMotion(option: EChartsOption, override?: Motion): EChartsOption {
  const motion = motionOf(option, override)
  const fields = seriesOf(motion)
  return {
    ...option,
    ...motion,
    series: seriesOf(option).map((s, i) => ({ ...s, ...fields[i] })),
  } as EChartsOption
}

/** Brings the instance to its container's size, true when that changed it. A resize ends any running tween. */
function fitContainer(chart: ECharts, container: HTMLElement): boolean {
  if (chart.getWidth() === container.clientWidth && chart.getHeight() === container.clientHeight)
    return false
  chart.resize()
  return true
}

export function EChart({
  option,
  dataKey,
  className,
  onInit,
  afterRender,
}: {
  option: EChartsOption
  /** Identity of what the chart draws, the option tweens only when it changes after first paint. */
  dataKey: unknown
  className?: string
  /** The live instance, for callers that need to reach past the option (PNG export). */
  onInit?: (chart: ECharts | null) => void
  /**
   * Runs after each `setOption` and `resize()`, where `dispatchAction` works, unlike `onInit`. Disposes run before the next call and on unmount.
   */
  afterRender?: (chart: ECharts) => () => void
}) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const [echarts, setEcharts] = useState<EchartsModule | null>(null)
  const onInitRef = useRef(onInit)
  onInitRef.current = onInit
  const afterRenderRef = useRef(afterRender)
  afterRenderRef.current = afterRender
  const dataKeyRef = useRef(dataKey)
  dataKeyRef.current = dataKey
  const optionRef = useRef(option)
  optionRef.current = option
  const reducedMotion = useReducedMotion()
  const reducedMotionRef = useRef(reducedMotion)
  reducedMotionRef.current = reducedMotion
  const paintedRef = useRef(false)
  const appliedKeyRef = useRef<unknown>(undefined)
  const disposeHookRef = useRef<(() => void) | null>(null)

  const runAfterRender = (chart: ECharts) => {
    disposeHookRef.current?.()
    disposeHookRef.current = afterRenderRef.current?.(chart) ?? null
  }

  useEffect(() => {
    let cancelled = false
    loadEcharts()
      .then((mod) => {
        if (!cancelled) setEcharts(mod)
      })
      .catch((error: unknown) => {
        if (!cancelled) console.error("Failed to load echarts", error)
      })
    return () => {
      cancelled = true
    }
  }, [])

  useEffect(() => {
    const container = ref.current
    if (!container || !echarts) return
    const chart = echarts.init(container)
    chartRef.current = chart
    paintedRef.current = false
    onInitRef.current?.(chart)
    const untrackHoverRow = trackHoverRow(chart)
    const observer = new ResizeObserver(() => {
      if (fitContainer(chart, container)) runAfterRender(chart)
    })
    observer.observe(container)
    return () => {
      observer.disconnect()
      untrackHoverRow()
      disposeHookRef.current?.()
      disposeHookRef.current = null
      chart.dispose()
      chartRef.current = null
      onInitRef.current?.(null)
    }
  }, [echarts])

  useEffect(() => {
    // `echarts` is a dependency because the chart is created after the lazy module loads.
    const chart = chartRef.current
    if (!chart || !ref.current) return
    // Before the option, so the observer does not cut the tween short when the height changed with the data.
    if (paintedRef.current) fitContainer(chart, ref.current)
    const snap = !paintedRef.current || Object.is(appliedKeyRef.current, dataKeyRef.current)
    const off = reducedMotionRef.current
    paintedRef.current = true
    appliedKeyRef.current = dataKeyRef.current
    // Before the option, so an option's own `aria` wins.
    chart.setOption(
      { aria: { enabled: true }, ...withMotion(option, off ? OFF : snap ? SNAP : {}) },
      true,
    )
    // The snap is for this paint only, later interactions such as a legend toggle animate.
    if (snap && !off) chart.setOption(motionOf(option))
    runAfterRender(chart)
  }, [option, echarts])

  // The setting can change while the chart is mounted, without a new option.
  useEffect(() => {
    const chart = chartRef.current
    if (!chart || !paintedRef.current) return
    // A snap first, or switching motion back on would fade the labels in.
    chart.setOption(motionOf(optionRef.current, reducedMotion ? OFF : SNAP))
    if (!reducedMotion) chart.setOption(motionOf(optionRef.current))
    runAfterRender(chart)
  }, [reducedMotion])

  // Nothing to draw into until the module has loaded and the init effect above has run.
  if (!echarts) return null

  return <div ref={ref} className={className ?? "h-full w-full"} />
}
