"use client"

import type { KeyboardEvent } from "react"
import { Slider as SliderPrimitive } from "@base-ui/react/slider"
import type { BaseUIEvent } from "@base-ui/react/types"

import { cn } from "@/lib/utils"

/** Leaves an arrow with Ctrl, Alt or Meta to the app's shortcuts, which Base UI would keep from `window`. */
function passModifiedArrow(event: KeyboardEvent<HTMLInputElement>) {
  if (!event.key.startsWith("Arrow")) return
  if (!event.ctrlKey && !event.altKey && !event.metaKey) return
  // The thumb's prop type omits the Base UI method its events carry.
  ;(event as BaseUIEvent<typeof event>).preventBaseUIHandler()
  // Keeps the native range input still, but only after the shortcuts ran,
  // since they skip an event that is already prevented.
  const pressed = event.nativeEvent
  window.addEventListener(
    "keydown",
    (e) => {
      if (e === pressed) e.preventDefault()
    },
    { once: true },
  )
}

function Slider({
  className,
  valueText,
  "aria-label": ariaLabel,
  ...props
}: SliderPrimitive.Root.Props & {
  className?: string
  /** The spoken value of a single-value slider, the number by default. */
  valueText?: string
}) {
  // A range slider (an array value) gets one thumb per entry, plain sliders
  // (a bare number) keep the single thumb they always had.
  const { value, defaultValue } = props
  const values = Array.isArray(value) ? value : Array.isArray(defaultValue) ? defaultValue : null
  const count = values?.length ?? 1

  return (
    <SliderPrimitive.Root
      data-slot="slider"
      aria-label={ariaLabel}
      className={cn("relative flex w-full items-center data-disabled:opacity-50", className)}
      {...props}
    >
      {/* The padding takes presses on the half of the thumb that hangs over each end of the track. */}
      <SliderPrimitive.Control
        data-slot="slider-control"
        className="relative -mx-2 flex flex-1 items-center px-2 py-2"
      >
        <div className="relative flex flex-1 items-center">
          <SliderPrimitive.Track
            data-slot="slider-track"
            className="relative h-1.5 w-full grow overflow-hidden rounded-full bg-muted"
          >
            <SliderPrimitive.Indicator data-slot="slider-indicator" className="bg-primary" />
          </SliderPrimitive.Track>
          {Array.from({ length: count }, (_, index) => (
            <SliderPrimitive.Thumb
              key={index}
              index={index}
              data-slot="slider-thumb"
              aria-label={values ? undefined : ariaLabel}
              getAriaValueText={values || valueText === undefined ? undefined : () => valueText}
              onKeyDown={passModifiedArrow}
              className="block size-4 shrink-0 rounded-full border border-primary bg-background shadow-sm has-focus-visible:ring-3 has-focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50"
            />
          ))}
        </div>
      </SliderPrimitive.Control>
    </SliderPrimitive.Root>
  )
}

export { Slider }
