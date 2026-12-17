/** The loading, empty, error and not-found states shared by every page. */
import type { ReactNode } from "react"
import { Link, useLocation } from "react-router"
import { Button } from "@/components/ui/button"
import { Header } from "@/components/shell/Header"
import { errorText } from "@/lib/format"

export function LoadingState({ label = "Loading…" }: { label?: string }) {
  return (
    <p role="status" className="p-4 text-sm text-muted-foreground">
      {label}
    </p>
  )
}

export function EmptyState({ children }: { children: ReactNode }) {
  return <p className="text-sm text-muted-foreground">{children}</p>
}

interface ErrorStateProps {
  error: unknown
  refetch: () => unknown
}

export function ErrorState({ error, refetch }: ErrorStateProps) {
  return (
    <div role="alert" className="flex flex-col items-start gap-2 p-4 text-sm">
      <p className="text-destructive">{errorText(error)}</p>
      <Button variant="outline" size="sm" onClick={() => void refetch()}>
        Retry
      </Button>
    </div>
  )
}

/** A full page, the top bar included, for an unknown route or a bad identifier. */
export function NotFound() {
  const { pathname } = useLocation()
  return (
    <div className="flex h-full flex-col">
      <Header />
      <div className="flex flex-col items-start gap-2 p-4 text-sm">
        <h1 className="text-lg font-medium">Page not found</h1>
        <p className="font-mono text-muted-foreground">{pathname}</p>
        <Link to="/" className="underline underline-offset-2">
          Back to the Overview
        </Link>
      </div>
    </div>
  )
}
