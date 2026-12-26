import { AddToReportMenu, AdjustInChat } from "@/features/assistant"
import { BoardView } from "@/features/boards"
import { isNotFound } from "@/lib/api/errors"
import { useProjectFiles } from "@/lib/api/queries"
import { dirName } from "@/lib/file-kind"
import { useTabField } from "@/workspace"
import { FileContent } from "./FileContent"
import { DownloadButton, FileFacts } from "./FileFacts"
import type { FileDescriptor } from "./kind"
import { RunContext } from "./RunContext"

export function FigureSection({ entity }: { entity: FileDescriptor }) {
  const { projectId, path } = entity
  const [runId] = useTabField("run")
  const context = <RunContext projectId={projectId} path={path} runId={runId} />
  const {
    data: listing,
    dataUpdatedAt,
    error,
  } = useProjectFiles(projectId, dirName(path), { throwOnError: false })
  const entry = listing?.entries.find((e) => e.path === path && e.kind === "file")
  if (isNotFound(error) || (listing && !entry)) {
    return (
      <div className="flex flex-col gap-2 px-3 py-4">
        <p className="text-sm text-muted-foreground">This file is not in the project.</p>
        {context}
      </div>
    )
  }
  return (
    <div className="flex h-full flex-col">
      {(entry || error) && (
        <div className="flex shrink-0 flex-col gap-2 px-3 pt-3">
          {entry ? (
            <FileFacts projectId={projectId} entry={entry} />
          ) : (
            <div className="flex items-center justify-between gap-3">
              <p role="alert" className="text-xs text-destructive">
                The file&apos;s details could not be loaded.
              </p>
              <DownloadButton projectId={projectId} path={path} />
            </div>
          )}
          {context}
        </div>
      )}
      <div className="min-h-0 flex-1">
        <BoardView
          projectId={projectId}
          kind="figure"
          scopeId={path}
          renderAdjust={(target) => <AdjustInChat projectId={projectId} target={target} />}
          renderExtra={(address) => <AddToReportMenu projectId={projectId} address={address} />}
          empty={(reasons) => (
            <FileContent
              projectId={projectId}
              path={path}
              size={entry?.size ?? null}
              // Without a digest, any new listing may mean new content.
              revision={entry?.digest ?? String(dataUpdatedAt)}
              reasons={reasons}
            />
          )}
        />
      </div>
    </div>
  )
}
