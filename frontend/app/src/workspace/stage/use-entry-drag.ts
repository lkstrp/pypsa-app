import { useEffect, useRef } from "react"
import { draggable } from "@atlaskit/pragmatic-drag-and-drop/element/adapter"
import type { TabDescriptor } from "../kinds"
import { refOf } from "../layout/store"
import { ENTRY_DRAG, type DragSource } from "./resolve-drop"

/** Makes the returned element's node drag `desc` onto the stage as an entry, while `enabled`. */
export function useEntryDrag<E extends HTMLElement>(desc: TabDescriptor, enabled = true) {
  const ref = useRef<E>(null)
  const latest = useRef<DragSource>({ type: ENTRY_DRAG, ref: refOf(desc), desc })
  latest.current = { type: ENTRY_DRAG, ref: refOf(desc), desc }
  useEffect(() => {
    const el = ref.current
    if (!el || !enabled) return
    return draggable({ element: el, getInitialData: () => latest.current })
  }, [enabled])
  return ref
}
