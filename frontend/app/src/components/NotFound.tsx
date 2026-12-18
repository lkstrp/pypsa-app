import { Link, useLocation } from "react-router"
import { FileQuestion } from "lucide-react"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { useDocumentTitle } from "@/lib/document-title"
import { GlobalPage } from "@/components/global-page"
import { cn } from "@/lib/utils"

/**
 * Says a stale or mistyped link did not resolve, as the router's catch-all or for a tab whose content is gone.
 */
export function NotFound({
  variant = "outline",
  className,
  framed = false,
}: {
  variant?: "outline" | "link"
  className?: string
  /** Wrap in the global page card, for the router's catch-all. */
  framed?: boolean
}) {
  const { pathname } = useLocation()
  useDocumentTitle("Not found")
  const block = (
    <Empty className={cn("h-full border-0", className)}>
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FileQuestion />
        </EmptyMedia>
        <EmptyTitle>Page not found</EmptyTitle>
        <EmptyDescription>
          Nothing matches <code className="font-mono">{pathname}</code>.
        </EmptyDescription>
      </EmptyHeader>
      <EmptyContent>
        <Button variant={variant} render={<Link to="/projects" />}>
          Go to projects
        </Button>
      </EmptyContent>
    </Empty>
  )
  return framed ? <GlobalPage width="center">{block}</GlobalPage> : block
}
