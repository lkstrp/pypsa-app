/** The map tab's left drawer with its layers list, non-modal. */
import { useEffect, useRef } from "react"
import { useDescriptor } from "@/workspace"
import LayersView from "./LayersView"
import { useMapUi, useRegisterLayersView } from "./ui"

export function LayersDrawer() {
  const desc = useDescriptor("map")
  const { picker, setDrawer } = useMapUi(desc.mapId)
  const root = useRef<HTMLDivElement>(null)
  // The drawer hosts the add-layer picker while it is mounted.
  useRegisterLayersView(desc.mapId)

  // Only an Escape from inside this pane (its compare half, else its group) closes the drawer, and it claims the key.
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented || picker) return
      const pane = root.current?.closest("[data-compare-half], [data-group-id]")
      if (!pane || !(e.target instanceof Node) || !pane.contains(e.target)) return
      e.preventDefault()
      setDrawer(false)
    }
    document.addEventListener("keydown", onKeyDown)
    return () => document.removeEventListener("keydown", onKeyDown)
  })

  return (
    <div ref={root} className="contents">
      <LayersView desc={desc} />
    </div>
  )
}
