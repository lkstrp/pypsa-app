/** A hand-driven `IntersectionObserver` that reports nothing until a test says so. */
import { act } from "@testing-library/react"
import { vi } from "vitest"

/** Gives the pane classes their overflow, which jsdom loads no stylesheet for. */
export function stylePanes() {
  const styles = document.createElement("style")
  styles.textContent = [
    ".overflow-y-auto { overflow-y: auto }",
    ".overflow-y-scroll { overflow-y: scroll }",
    ".overflow-y-hidden { overflow-y: hidden }",
  ].join("\n")
  document.head.append(styles)
  return () => styles.remove()
}

export function stubIntersection() {
  const observers = new Set<FakeObserver>()

  class FakeObserver {
    targets = new Set<Element>()
    deliver: IntersectionObserverCallback
    options: IntersectionObserverInit
    constructor(deliver: IntersectionObserverCallback, options: IntersectionObserverInit = {}) {
      this.deliver = deliver
      this.options = options
    }
    observe(target: Element) {
      this.targets.add(target)
      observers.add(this)
    }
    unobserve(target: Element) {
      this.targets.delete(target)
    }
    disconnect() {
      this.targets.clear()
      observers.delete(this)
    }
  }
  vi.stubGlobal("IntersectionObserver", FakeObserver)

  const report = (isIntersecting: boolean, within: ParentNode) =>
    act(() => {
      for (const observer of [...observers]) {
        const entries = [...observer.targets]
          .filter((target) => within.contains(target))
          .map((target) => ({ target, isIntersecting }) as IntersectionObserverEntry)
        if (entries.length) observer.deliver(entries, observer as unknown as IntersectionObserver)
      }
    })

  return {
    observers,
    enter: (within: ParentNode = document) => report(true, within),
    leave: (within: ParentNode = document) => report(false, within),
  }
}
