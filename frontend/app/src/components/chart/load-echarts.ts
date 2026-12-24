/**
 * Loads the full echarts build and the chart font once per page, apart from EChart.tsx so the export passes the fast-refresh lint rule.
 */
import type * as EchartsNamespace from "echarts"
import { chartStyle } from "@/lib/chart-style"

export type EchartsModule = typeof EchartsNamespace

let echartsPromise: Promise<EchartsModule> | null = null

/** Loads the chart font, since text the still first paint draws without it would keep the fallback. */
async function loadFont(): Promise<void> {
  const { family, regular, emphasis, text } = chartStyle(false).font
  // Absent in jsdom.
  if (!document.fonts) return
  await Promise.allSettled(
    [regular, emphasis].map((weight) => document.fonts.load(`${weight} ${text}px ${family}`)),
  )
}

/**
 * A rejection (a chunk request lost to a network blip) clears the cached
 * promise instead of caching the rejection forever, so the next mount's
 * `loadEcharts()` call retries the import rather than replaying the same
 * failure indefinitely.
 */
export function loadEcharts(): Promise<EchartsModule> {
  echartsPromise ??= Promise.all([import("echarts"), loadFont()]).then(
    ([echarts]) => echarts,
    (error: unknown) => {
      echartsPromise = null
      throw error
    },
  )
  return echartsPromise
}
