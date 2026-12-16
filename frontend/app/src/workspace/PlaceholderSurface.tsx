import { X } from "lucide-react"
import { Button } from "@/components/ui/button"

/** Stands in for a ref that cannot be resolved: unknown kind, undecodable id, deleted or inaccessible. */
export function PlaceholderSurface({ token, onClose }: { token: string; onClose: () => void }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
      <code className="max-w-full truncate text-sm text-muted-foreground">{token}</code>
      <p className="text-sm">This item is unavailable</p>
      <Button variant="outline" size="sm" onClick={onClose}>
        <X />
        Close
      </Button>
    </div>
  )
}
