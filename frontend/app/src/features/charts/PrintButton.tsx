/** The toolbar's print action of a report or board, which also binds the print shortcut. */
import { Printer } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { useShortcutLabel } from "@/lib/shortcuts/store"
import { usePrint } from "./print"

export function PrintButton() {
  const print = usePrint()
  const shortcut = useShortcutLabel("page.print")
  return (
    <IconButton label="Print" shortcut={shortcut} onClick={print}>
      <Printer className="size-4" />
    </IconButton>
  )
}
