/** What a failed file link says, and the retry at the current state once a run's version is gone. */
import type { ReactNode } from "react"
import { Link } from "react-router"
import { Alert, AlertDescription } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { isRunVersionGone, linkErrorText, type LinkError } from "@/lib/api/project-files"
import { tabHref } from "@/workspace"

/** A run in progress is a state to wait out, not a failure. */
const isNotice = (error: LinkError) => error.status === 409

/** The error in words, with its way on: the blocking run, or the current file. */
export function LinkErrorNotice({
  error,
  projectId,
  text = linkErrorText(error),
  onOpenCurrent,
  className,
}: {
  error: LinkError
  projectId: string
  text?: ReactNode
  /** Offered when the run's version has been dropped. */
  onOpenCurrent?: () => void
  className?: string
}) {
  return (
    <Alert
      variant={isNotice(error) ? "default" : "destructive"}
      className={className ?? "rounded-none border-0 bg-transparent px-5 py-1 text-panel"}
    >
      <AlertDescription className="text-2xs">
        {text}
        {error.status === 409 && error.run_id && (
          <>
            {" "}
            <Link to={tabHref({ kind: "run", runId: error.run_id, projectId })}>View run</Link>
          </>
        )}
        {isRunVersionGone(error) && onOpenCurrent && (
          <Button variant="link" size="xs" onClick={onOpenCurrent}>
            Open current file
          </Button>
        )}
      </AlertDescription>
    </Alert>
  )
}
