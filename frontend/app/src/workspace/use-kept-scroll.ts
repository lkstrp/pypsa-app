import { useEffect, type RefObject } from "react"
import { useTabEntry } from "./hooks"
import { refKey } from "./layout/model"
import { refOf } from "./layout/store"

/** Scroll positions by surface key. In memory only, so a reload starts at the top. */
const positions = new Map<string, number>()

/**
 * Keeps the scroll position of a tab's scroller while the tab is hidden.
 * Hidden tabs unmount, so the position is saved on every scroll and restored on
 * mount, once the content is tall enough to reach it. The scroller must be
 * mounted with the host component, not behind a loading state.
 */
export function useKeptScroll(ref: RefObject<HTMLElement | null>) {
  const key = refKey(refOf(useTabEntry().entry.desc))

  useEffect(() => {
    const el = ref.current
    if (!el) return
    const target = positions.get(key) ?? 0
    let pending = target > 0
    const reachable = () => el.scrollHeight - el.clientHeight >= target
    const restore = () => {
      if (!pending || !reachable()) return
      pending = false
      el.scrollTop = target
      observer?.disconnect()
    }
    // A user scroll while waiting for the content wins over the restore.
    const cancel = () => {
      pending = false
      observer?.disconnect()
    }
    const onScroll = () => {
      if (!pending) positions.set(key, el.scrollTop)
    }
    const observer = typeof ResizeObserver === "undefined" ? undefined : new ResizeObserver(restore)
    restore()
    if (pending) {
      observer?.observe(el)
      for (const child of Array.from(el.children)) observer?.observe(child)
    }
    el.addEventListener("scroll", onScroll, { passive: true })
    el.addEventListener("wheel", cancel, { passive: true })
    el.addEventListener("touchstart", cancel, { passive: true })
    return () => {
      observer?.disconnect()
      el.removeEventListener("scroll", onScroll)
      el.removeEventListener("wheel", cancel)
      el.removeEventListener("touchstart", cancel)
    }
  }, [ref, key])
}
