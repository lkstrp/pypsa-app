/**
 * The network layer's encoding editor: carrier, the four picker channels, the flow, pie and
 * split switches, the colormaps and the glyph scale, grouped Buses, Branches and Display.
 * The toolbar's chips and its More popover and the map tab's style sheet mount the same parts.
 */
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { type ReactNode, useEffect, useId, useState } from "react"
import { COLORMAPS, type Colormap } from "@/lib/chart-style"
import { Button } from "@/components/ui/button"
import { FieldLabel } from "@/components/ui/field"
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Slider } from "@/components/ui/slider"
import { Switch } from "@/components/ui/switch"
import { useEditing, type ControlsProps } from "./editing"
import {
  channelLabel,
  pickerGroups,
  pieApplicable,
  splitApplicable,
  type PickerChannel,
} from "./model"
import { SourcePicker } from "./picker"

const CHANNEL_LABEL: Record<PickerChannel, string> = {
  size: "Size",
  buscolor: "Bus color",
  width: "Width",
  branchcolor: "Branch color",
}

/** Capitalizes a colormap name for display. */
const cap = (c: Colormap) => c[0].toUpperCase() + c.slice(1)

/** log2(0.25) to log2(4), the slider domain of the ×0.25-×4 scale. */
const SCALE_MIN = -2
const SCALE_MAX = 2

const toExponent = (scale: number) => Math.log2(scale)
const fromExponent = (exponent: number) => 2 ** exponent
/** Values below 1 get two decimals so the ×0.25 floor does not round to ×0.3. */
const formatScale = (scale: number) => (scale < 1 ? scale.toFixed(2) : scale.toFixed(1))

/**
 * A channel's picker trigger: a pill showing the channel name, plus the
 * resolved source's label once one is chosen. Its own popover is ordinary - picking a source applies
 * immediately and closes it.
 */
export function ChannelPickerTrigger({
  channel,
  disabled,
  ...editing
}: { channel: PickerChannel; disabled?: boolean } & Pick<
  ReturnType<typeof useEditing>,
  "sources" | "encoding" | "onChannel"
>) {
  const { sources, encoding, onChannel } = editing
  const [open, setOpen] = useState(false)
  const res = encoding.resolutions[channel]
  const label = channelLabel(res)
  const value = res.state === "active" ? res.ref : null

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger
        render={
          <Button
            variant="outline"
            size="xs"
            shape="pill"
            className="h-7 min-w-0 shrink gap-1.5 px-2.5"
            disabled={disabled}
          />
        }
      >
        <span className="truncate">
          {label === null ? CHANNEL_LABEL[channel] : `${CHANNEL_LABEL[channel]} – ${label}`}
        </span>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-64 p-1">
        <SourcePicker
          groups={pickerGroups(sources, channel)}
          value={value}
          onChange={(ref) => {
            onChannel(channel, ref)
            setOpen(false)
          }}
        />
      </PopoverContent>
    </Popover>
  )
}

/** The compact colormap picker under an active color channel row. */
function ColormapSelect({
  label,
  value,
  onChange,
  disabled,
}: {
  disabled?: boolean
  label: string
  value: Colormap
  onChange: (c: Colormap) => void
}) {
  const items = COLORMAPS.map((c) => ({ value: c, label: cap(c) }))
  return (
    <Select
      value={value}
      onValueChange={(v) => v && onChange(v as Colormap)}
      items={items}
      disabled={disabled}
    >
      <SelectTrigger aria-label={`${label} colormap`} className="ml-auto h-6 w-28" size="sm">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {COLORMAPS.map((c) => (
          <SelectItem key={c} value={c}>
            {cap(c)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

/** A switch row whose accessible name comes from its label text. */
function SwitchRow({
  label,
  checked,
  onCheckedChange,
  disabled,
  disabledReason,
}: {
  label: string
  checked: boolean
  onCheckedChange: (v: boolean) => void
  disabled?: boolean
  /** Shown in a tooltip on the row while it is disabled. */
  disabledReason?: string
}) {
  const row = (
    <label className="flex items-center justify-between gap-2 py-0.5 text-xs text-muted-foreground">
      <span className={disabled ? "opacity-50" : undefined}>{label}</span>
      <Switch size="sm" checked={checked} onCheckedChange={onCheckedChange} disabled={disabled} />
    </label>
  )
  if (!disabled || !disabledReason) return row
  return (
    <Tooltip>
      <TooltipTrigger render={row} />
      <TooltipContent>{disabledReason}</TooltipContent>
    </Tooltip>
  )
}

/** One labelled group of the editor, ruled off from the one above. */
function EditorSection({
  title,
  first,
  children,
}: {
  title: string
  first?: boolean
  children: ReactNode
}) {
  return (
    <section className={first ? "flex flex-col gap-1.5" : "flex flex-col gap-1.5 border-t pt-3"}>
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {children}
    </section>
  )
}

/** The carrier the layer is drawn for; a single-carrier network shows it as plain text. */
export function CarrierField({ params, onParams, data, disabled }: ControlsProps) {
  const carrierId = useId()
  const carriers = data?.geo.carriers ?? []
  if (carriers.length === 0) return null
  const carrier = params.carrier || data?.geo.carrier || ""
  const items = carriers.map((c) => ({ value: c, label: c }))
  return (
    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
      {carriers.length === 1 ? (
        <>
          <span>Carrier</span>
          <span className="text-foreground">{carriers[0]}</span>
        </>
      ) : (
        <>
          <FieldLabel htmlFor={carrierId} className="text-xs font-normal text-muted-foreground">
            Carrier
          </FieldLabel>
          <Select
            value={carrier}
            onValueChange={(v) => v && onParams({ ...params, carrier: v })}
            items={items}
            disabled={disabled}
          >
            <SelectTrigger id={carrierId} className="w-40" size="sm">
              <SelectValue placeholder="Select carrier" />
            </SelectTrigger>
            <SelectContent>
              {carriers.map((c) => (
                <SelectItem key={c} value={c}>
                  {c}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </>
      )}
    </div>
  )
}

export function NetworkControls(props: ControlsProps & { carrier?: boolean }) {
  const { params, onParams, carrier = true, disabled } = props
  const { sources, encoding, patch, onChannel } = useEditing(props)
  const { resolutions } = encoding
  const picker = { sources, encoding, onChannel, disabled }

  // The slider drags in exponent space so it reads as logarithmic. Only the
  // commit writes back, so a drag never spams history.
  const [exponent, setExponent] = useState(() => toExponent(encoding.scale))
  useEffect(() => setExponent(toExponent(encoding.scale)), [encoding.scale])

  return (
    <div className="flex flex-col gap-3">
      <EditorSection title="Buses" first>
        {carrier && <CarrierField {...props} />}
        <ChannelPickerTrigger channel="size" {...picker} />
        <SwitchRow
          label="Per-carrier pies"
          checked={params.pie}
          onCheckedChange={(pie) => patch({ pie })}
          disabled={disabled || !pieApplicable(resolutions.size)}
          disabledReason={
            pieApplicable(resolutions.size)
              ? undefined
              : "Pies need a size source that is a statistic, split by carrier."
          }
        />
        <SwitchRow
          label="Split +/-"
          checked={params.split}
          onCheckedChange={(split) => patch({ split })}
          disabled={disabled || !splitApplicable(resolutions.size)}
          disabledReason={
            splitApplicable(resolutions.size)
              ? undefined
              : "Split needs a size source with positive and negative values."
          }
        />
        <div className="flex items-center gap-2">
          <ChannelPickerTrigger channel="buscolor" {...picker} />
          {resolutions.buscolor.state === "active" && (
            <ColormapSelect
              label="Bus color"
              value={encoding.busColormap}
              disabled={disabled}
              onChange={(busCmap) => patch({ busCmap })}
            />
          )}
        </div>
      </EditorSection>

      <EditorSection title="Branches">
        <ChannelPickerTrigger channel="width" {...picker} />
        <div className="flex items-center gap-2">
          <ChannelPickerTrigger channel="branchcolor" {...picker} />
          {resolutions.branchcolor.state === "active" && (
            <ColormapSelect
              label="Branch color"
              value={encoding.branchColormap}
              disabled={disabled}
              onChange={(branchCmap) => patch({ branchCmap })}
            />
          )}
        </div>
        {encoding.flowAvailable && (
          <SwitchRow
            label="Flow arrows"
            checked={encoding.flowOn}
            onCheckedChange={(flow) => patch({ flow })}
            disabled={disabled}
          />
        )}
      </EditorSection>

      <EditorSection title="Display">
        <div className="flex items-center gap-2 text-xs">
          <span className="text-muted-foreground">Glyph scale</span>
          <span className="ml-auto tabular-nums">×{formatScale(fromExponent(exponent))}</span>
          <Button
            variant="muted"
            size="xs"
            disabled={disabled || exponent === 0}
            onClick={() => {
              setExponent(0)
              onParams({ ...params, scale: 1 })
            }}
          >
            Reset
          </Button>
        </div>
        <Slider
          aria-label="Glyph scale"
          disabled={disabled}
          min={SCALE_MIN}
          max={SCALE_MAX}
          step={0.05}
          value={exponent}
          onValueChange={(v) => setExponent(v as number)}
          onValueCommitted={(v) => patch({ scale: fromExponent(v as number) })}
        />
      </EditorSection>
    </div>
  )
}
