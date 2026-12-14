/**
 * The network layer's toolbar: the carrier picker, the Size/Width encoding chips,
 * the Flow toggle, the More editor, and the selection badge. Renders as the
 * `Toolbar` row above the map canvas.
 */
import type { ReactNode } from "react"
import { X } from "lucide-react"
import { Toolbar } from "@/workspace"
import { Badge } from "@/components/ui/badge"
import { CarrierField } from "./Controls"
import type { ControlsProps } from "./editing"
import { EncodingChips, MoreEditor } from "./editor"

export function NetworkToolbar(
  props: ControlsProps & {
    selectionCount: number
    onClearSelection: () => void
    /** Hosts' own controls, after the selection badge. */
    trailing?: ReactNode
  },
) {
  const { selectionCount, onClearSelection, trailing, ...controls } = props

  return (
    <Toolbar
      end={
        (selectionCount > 0 || trailing) && (
          <>
            {selectionCount > 0 && (
              <Badge variant="secondary" size="lg">
                {selectionCount} selected
                <button
                  type="button"
                  aria-label="Clear selection"
                  onClick={onClearSelection}
                  className="rounded-full p-0.5 hover:bg-foreground/10"
                >
                  <X className="size-3" />
                </button>
              </Badge>
            )}
            {trailing}
          </>
        )
      }
    >
      <CarrierField {...controls} />
      <div className="flex max-w-full min-w-0 items-center gap-1.5">
        <EncodingChips {...controls} />
        <MoreEditor {...controls} />
      </div>
    </Toolbar>
  )
}
