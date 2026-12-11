import type { Ref } from "react"
import { Button } from "@/components/ui/button"

/** The centred call to action of a map with no layers. */
export function EmptyMap({
  onAdd,
  buttonRef,
}: {
  onAdd(): void
  buttonRef?: Ref<HTMLButtonElement>
}) {
  return (
    <div className="absolute inset-0 pointer-events-none z-raised flex items-center justify-center p-4">
      <Button
        ref={buttonRef}
        type="button"
        size="lg"
        className="pointer-events-auto max-md:h-11"
        onClick={onAdd}
      >
        Add a layer
      </Button>
    </div>
  )
}
