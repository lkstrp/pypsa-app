import { Wallet } from "lucide-react"
import { IconButton } from "@/components/icon-button"
import { cn } from "@/lib/utils"
import { openSettings } from "@/lib/stores/dialogs"
import { useBalanceCue } from "./use-balance-cue"

/** The balance as a rail icon, toned by how much credit is left. */
export function BalanceCue() {
  const cue = useBalanceCue()
  if (!cue) return null
  return (
    <IconButton
      label={cue.label}
      side="right"
      variant="dock"
      size="default"
      onClick={() => openSettings("usage")}
    >
      <Wallet className={cn("size-4", cue.tone)} />
    </IconButton>
  )
}
