/** The notice on a run's file whose version was dropped, with the way to the current file. */
import { Alert, AlertDescription } from "@/components/ui/alert"
import { fileHref } from "@/lib/api/project-files"

export function GoneFileNotice({
  projectId,
  path,
  className,
}: {
  projectId: string
  path: string
  className?: string
}) {
  return (
    <Alert
      variant="destructive"
      className={className ?? "rounded-none border-0 bg-transparent px-5 py-1 text-panel"}
    >
      <AlertDescription className="text-2xs">
        The files of this run are no longer kept.{" "}
        <a href={fileHref(projectId, path)} className="underline underline-offset-2">
          Open current file
        </a>
      </AlertDescription>
    </Alert>
  )
}
