import { Badge } from "@/components/ui/badge"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useAuth } from "@/lib/stores/auth"

/** Marks an entry whose use is counted at zero, while budgets are on. */
export function NoPriceBadge({ priced }: { priced: boolean | null }) {
  const billing = useAuth().version?.billing ?? false
  if (!billing || priced !== false) return null

  return (
    <Tooltip>
      <TooltipTrigger render={<Badge variant="warning" tabIndex={0} />}>No price</TooltipTrigger>
      <TooltipContent>Use is counted and costs nothing.</TooltipContent>
    </Tooltip>
  )
}
