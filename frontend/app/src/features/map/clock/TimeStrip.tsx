/**
 * The map's docked time strip, a single-point bucket scrubber: step, slider, play and readout. Data
 * props only, no query wiring - the host owns the axis and selection state
 * and drives it through onChange/onCommit.
 */
import { useEffect, useRef, type ComponentProps, type JSX, type KeyboardEvent } from "react"
import { Pause, Play } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { Slider } from "@/components/ui/slider"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import {
  bucketLabel,
  bucketStarts,
  STEP_LABEL,
  type Axis,
  type Step,
  type TimeSelection,
} from "./axis"

/** How long after the last keyed step it is saved while the key stays down, longer than the gap between key repeats. */
const COMMIT_DELAY_MS = 500

export function TimeStrip({
  axis,
  value,
  onChange,
  onCommit,
  playing,
  onPlayingChange: setPlaying,
}: {
  axis: Axis | null
  value: TimeSelection
  /** Live, on every drag move, arrow key, toggle change. */
  onChange: (sel: TimeSelection) => void
  /** Drag end, key release or a pause while a key is held, playback pause, toggle change. */
  onCommit: (sel: TimeSelection) => void
  /** The owner runs playback (`useClock`); the strip only shows and toggles it. */
  playing: boolean
  onPlayingChange: (playing: boolean) => void
}): JSX.Element | null {
  // The commit handlers read the newest index, step and callback from here,
  // since a delayed commit can outlive the render that scheduled it.
  const latest = useRef({ index: value.index, step: value.step, onCommit })
  latest.current = { index: value.index, step: value.step, onCommit }
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const cancelPending = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
  }
  useEffect(() => cancelPending, [])

  const commitNow = () => {
    cancelPending()
    const { step, index } = latest.current
    latest.current.onCommit({ step, index })
  }
  const commitSoon = () => {
    cancelPending()
    timer.current = setTimeout(commitNow, COMMIT_DELAY_MS)
  }
  const flushPending = () => {
    if (timer.current !== null) commitNow()
  }

  const starts = axis ? bucketStarts(axis, value.step) : []
  const n = starts.length

  if (!axis) return null

  const onToggleChange = (values: string[]) => {
    const step = values[0] as Step | undefined
    if (!step) return
    cancelPending()
    setPlaying(false)
    const next: TimeSelection = { step, index: 0 }
    onChange(next)
    onCommit(next)
  }

  const onSliderChange = (index: number) => {
    setPlaying(false)
    latest.current.index = index
    onChange({ step: value.step, index })
  }

  // Base UI commits on every key repeat, so keyed steps are saved together
  // rather than each written to the tab and the map document.
  const onSliderCommitted: ComponentProps<typeof Slider>["onValueCommitted"] = (_, { reason }) => {
    if (reason === "track-press" || reason === "drag") {
      commitNow()
      return
    }
    commitSoon()
  }

  // Base UI has one large step for PageUp, PageDown and Shift+arrow, so the
  // page keys are handled here, and preventing the event keeps Base UI out.
  const onPageKey = (event: KeyboardEvent) => {
    if (event.key !== "PageUp" && event.key !== "PageDown") return
    if (event.ctrlKey || event.altKey || event.metaKey) return
    event.preventDefault()
    const jump = Math.max(1, Math.round((n - 1) / 10))
    const target = latest.current.index + (event.key === "PageUp" ? jump : -jump)
    const index = Math.min(n - 1, Math.max(0, target))
    if (index === latest.current.index) return
    onSliderChange(index)
    commitSoon()
  }

  const label = bucketLabel(value.step, starts[value.index] ?? axis.start, axis.datetime)
  const showsBuckets = value.step !== "all"

  return (
    <div data-slot="time-strip" className="flex shrink-0 flex-col border-t bg-background">
      <div className="flex flex-wrap items-center gap-3 px-3 pt-2 text-xs">
        <ToggleGroup
          variant="outline"
          spacing={0}
          size="sm"
          value={[value.step]}
          onValueChange={onToggleChange}
        >
          {axis.offered.map((step) => (
            <ToggleGroupItem key={step} value={step} aria-label={STEP_LABEL[step]}>
              {STEP_LABEL[step]}
            </ToggleGroupItem>
          ))}
        </ToggleGroup>
        <span className="flex items-center gap-3">
          <span className="font-mono">{label}</span>
          {showsBuckets && (
            <span className="font-mono">
              {value.index + 1} / {n}
            </span>
          )}
        </span>
      </div>
      <div className="flex items-center gap-2 px-3 py-2">
        <IconButton
          label={playing ? "Pause" : "Play"}
          onClick={() => {
            if (playing) {
              setPlaying(false)
              commitNow()
              return
            }
            cancelPending()
            // Starting from the last bucket has nowhere to advance to - wrap
            // to the first one instead of ticking once and immediately
            // stopping again.
            if (latest.current.index >= n - 1) {
              onChange({ step: value.step, index: 0 })
            }
            setPlaying(true)
          }}
          disabled={value.step === "all" || n <= 1}
        >
          {playing ? <Pause /> : <Play />}
        </IconButton>
        <div className="flex h-8 min-w-32 flex-1 items-center px-2">
          {showsBuckets && (
            <Slider
              aria-label="Time"
              valueText={label}
              min={0}
              // Base UI warns when min and max are equal.
              max={Math.max(1, n - 1)}
              step={1}
              // Shift+arrow moves by this, 10 by default. `onPageKey` has the page keys.
              largeStep={1}
              value={value.index}
              disabled={n <= 1}
              onValueChange={(index) => onSliderChange(index as number)}
              onValueCommitted={onSliderCommitted}
              onKeyDownCapture={onPageKey}
              onKeyUp={flushPending}
              onBlur={flushPending}
            />
          )}
        </div>
      </div>
    </div>
  )
}
