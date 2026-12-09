/**
 * The Size/Width chips, the Flow toggle and the More popover: the encoding editor that
 * sits in the map toolbar. A chip's own popover is ordinary and dismissable -
 * picking a source applies immediately and closes it. The More popover is
 * non-modal and never closes on map interaction: only its header X and the
 * trigger itself (toggling it shut) close it, so it can stay open while the
 * user pans, clicks or hovers the map to see live changes.
 */
import { useState } from "react"
import { SlidersHorizontal, X } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import { Toggle } from "@/components/ui/toggle"
import { ChannelPickerTrigger, NetworkControls } from "./Controls"
import { useEditing, type ControlsProps } from "./editing"

/** The Size and Width chips plus the Flow toggle, directly editable in the toolbar. */
export function EncodingChips(props: ControlsProps) {
  const { sources, encoding, patch, onChannel } = useEditing(props)
  const picker = { sources, encoding, onChannel }
  return (
    <div className="contents">
      <ChannelPickerTrigger channel="size" {...picker} />
      <ChannelPickerTrigger channel="width" {...picker} />
      {encoding.flowAvailable && (
        <Toggle
          variant="outline"
          size="sm"
          shape="pill"
          pressed={encoding.flowOn}
          onPressedChange={(flow) => patch({ flow })}
        >
          Flow
        </Toggle>
      )}
    </div>
  )
}

/**
 * The More button and its non-modal popover holding the network controls.
 * `onOpenChange` swallows outside-press and Escape so the popover only closes
 * from its own X or the trigger toggling it shut, letting map interaction stay
 * live underneath it.
 */
export function MoreEditor(props: ControlsProps) {
  const [open, setOpen] = useState(false)

  return (
    <Popover
      open={open}
      modal={false}
      onOpenChange={(next, eventDetails) => {
        if (next) {
          setOpen(true)
          return
        }
        if (eventDetails.reason === "trigger-press" || eventDetails.reason === "close-press")
          setOpen(false)
        // Any other reason (outside-press, escape-key, focus-out, ...) is swallowed,
        // the popover stays open so map interaction never closes it.
      }}
    >
      <PopoverTrigger render={<IconButton label="More" variant="ghost" size="icon-sm" />}>
        <SlidersHorizontal />
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80 gap-3 p-3.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">Encoding</span>
          <IconButton label="Close" size="icon-sm" variant="ghost" onClick={() => setOpen(false)}>
            <X className="size-3.5" />
          </IconButton>
        </div>
        {/* The toolbar already carries the carrier picker. */}
        <NetworkControls {...props} carrier={false} />
      </PopoverContent>
    </Popover>
  )
}
