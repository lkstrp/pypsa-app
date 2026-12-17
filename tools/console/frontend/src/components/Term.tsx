/** A glossary word with a dotted underline and its explanation on hover and focus. */
import { useId, type ReactNode } from "react"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { TERMS, type TermKey } from "@/lib/terms"

interface TermProps {
  term: TermKey
  children?: ReactNode
}

export function Term({ term, children }: TermProps) {
  const id = useId()
  return (
    <>
      {/* The popup is portalled so scrolling tables cannot clip it; it only mounts while open. */}
      <Tooltip>
        <TooltipTrigger
          delay={0}
          render={
            <span
              tabIndex={0}
              aria-describedby={id}
              className="cursor-help underline decoration-dotted underline-offset-2 outline-none focus-visible:ring-2 focus-visible:ring-ring"
            />
          }
        >
          {children ?? term}
        </TooltipTrigger>
        <TooltipContent side="bottom" align="start" className="block max-w-56 font-normal normal-case">
          {TERMS[term]}
        </TooltipContent>
      </Tooltip>
      {/* Hidden so a surrounding label's name stays the word; aria-describedby still reads it. */}
      <span id={id} hidden>
        {TERMS[term]}
      </span>
    </>
  )
}
