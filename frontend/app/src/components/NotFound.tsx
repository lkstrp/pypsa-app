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
import { ShellCardHeader, ShellCardTitle } from "@/components/ui/shell-card"

/**
 * Says a stale or mistyped link did not resolve, as the router's catch-all or for a tab whose content is gone.
 */
export function NotFound({
  variant = "outline",
  framed = false,
}: {
  variant?: "outline" | "link"
  /** Wrap in the global page card, for the router's catch-all. */
  framed?: boolean
}) {
  const { pathname } = useLocation()
  useDocumentTitle("Not found")
  const block = (
    <Empty className="h-full border-0">
      <EmptyHeader>
        <EmptyMedia variant="icon">
          <FileQuestion />
        </EmptyMedia>
        {/* The framed card header already says it. */}
        {!framed && <EmptyTitle>Page not found</EmptyTitle>}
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
  return framed ? (
    <GlobalPage
      width="center"
      header={
        <ShellCardHeader>
          <ShellCardTitle>Page not found</ShellCardTitle>
        </ShellCardHeader>
      }
    >
      {block}
    </GlobalPage>
  ) : (
    block
  )
}
