/** Prints the page once every chart on it is drawn, which the browser's own print does not wait for. */
import { useCallback, useEffect, useRef } from "react"
import { flushSync } from "react-dom"
import { toast } from "@/lib/api/queries"
import { useShortcut } from "@/lib/shortcuts/dispatch"

/** Opens each gate still closed on the page. */
const closed = new Set<() => void>()

/** Mounts every held-back chart before it returns. */
function openGates() {
  flushSync(() => closed.forEach((open) => open()))
}

/** Has `open` called when the page prints, until the returned release. */
export function holdGate(open: () => void): () => void {
  closed.add(open)
  // The browser takes the page as soon as the listeners return, so a chart still loading prints as its box.
  // Only `usePrint` can wait for it.
  window.addEventListener("beforeprint", openGates)
  return () => {
    closed.delete(open)
    if (closed.size === 0) window.removeEventListener("beforeprint", openGates)
  }
}

/** Prints with what is drawn by then, so one stuck chart cannot hold the page back for good. */
const LONGEST_WAIT_MS = 60_000
const POLL_MS = 100

/**
 * `ChartView` marks itself so until its chart, file state or error is up.
 * A hidden `Activity` disposes its charts, so their marks never clear and are skipped.
 */
const drawing = () =>
  document.querySelector(
    '[data-drawing]:not([style*="display: none"], [style*="display: none"] *)',
  ) !== null

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms))
const frame = () => new Promise((resolve) => requestAnimationFrame(resolve))

let printing = false

/** `page` aborts once the page that asked is gone, and nothing prints then. */
async function printDrawn(page: AbortSignal) {
  if (printing) return
  printing = true
  try {
    openGates()
    if (drawing()) {
      toast.info("Printing once every chart is drawn")
      const deadline = performance.now() + LONGEST_WAIT_MS
      while (!page.aborted && drawing() && performance.now() < deadline) await wait(POLL_MS)
      // ECharts paints on the frame after its option is set.
      await frame()
      await frame()
    }
    if (!page.aborted) window.print()
  } finally {
    printing = false
  }
}

/**
 * Prints the page once its charts are drawn, by the returned call or the print shortcut.
 * The browser's own print cannot wait, so one that catches a chart loading offers this one instead.
 */
export function usePrint(): () => void {
  const page = useRef<AbortController>(null)
  const print = useCallback(() => {
    if (page.current) void printDrawn(page.current.signal)
  }, [])
  useEffect(() => {
    const mounted = new AbortController()
    page.current = mounted
    const notice = () => {
      // The gates' own listeners may run after this one, and a chart counts as drawing only once mounted.
      openGates()
      if (!drawing()) return
      toast.info("Charts still loading print as empty boxes", {
        // Two boards side by side both ask for it.
        id: "print-undrawn",
        duration: 10_000,
        action: { label: "Print once drawn", onClick: print },
      })
    }
    window.addEventListener("beforeprint", notice, { signal: mounted.signal })
    return () => mounted.abort()
  }, [print])
  useShortcut("page.print", print)
  return print
}
