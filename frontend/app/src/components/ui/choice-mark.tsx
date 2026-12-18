import { Check } from "lucide-react"

import { cn } from "@/lib/utils"

/** The 14px radio or checkbox indicator of an ask row, round for one choice and square for many. */
export function ChoiceMark({
  checked,
  multiple = false,
  className,
}: {
  checked: boolean
  multiple?: boolean
  className?: string
}) {
  return (
    <span
      aria-hidden
      data-slot="choice-mark"
      className={cn(
        "flex size-3.5 shrink-0 items-center justify-center border",
        multiple ? "rounded-sm" : "rounded-full",
        checked ? "border-primary bg-primary text-primary-foreground" : "border-muted-foreground",
        className,
      )}
    >
      {checked && <Check className="size-2.5" />}
    </span>
  )
}
