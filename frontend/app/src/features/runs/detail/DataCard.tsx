/** One file of a run: figure slot, kind icon, name, size, directory and gist. */
import {
  Download,
  File as FileIcon,
  FileText,
  Globe,
  Image,
  Map as MapIcon,
  Network,
  Table2,
  type LucideIcon,
} from "lucide-react"
import { Link } from "react-router"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { LinkErrorNotice } from "@/components/references/file-link"
import { useFileLink } from "@/components/use-file-link"
import { isRunVersionGone, type LinkError } from "@/lib/api/project-files"
import { formatBytes } from "@/lib/format"
import { tabHref } from "@/workspace"
import { baseName, dirName, type DataFile, type FileKind } from "./data-card-model"

const KIND_ICON: Record<FileKind, LucideIcon> = {
  network: Network,
  grid: Globe,
  geometry: MapIcon,
  table: Table2,
  figure: Image,
  log: FileText,
  other: FileIcon,
}

function Slot({ file }: { file: DataFile }) {
  let body = null
  switch (file.state) {
    case "not_produced":
      body = <span>not produced</span>
      break
    case "pending":
      body = (
        <span className="flex items-center gap-2">
          <Spinner className="size-3.5" />
          pending
        </span>
      )
      break
    case "missing":
      body = <span>missing</span>
      break
    case "gone":
      body = <span>no longer kept</span>
      break
  }
  return (
    <div className="flex aspect-2/1 items-center justify-center rounded-t-md bg-muted/40 text-2xs text-muted-foreground">
      {body}
    </div>
  )
}

const NOTICE_CLASS = "relative z-raised rounded-none border-0 bg-transparent px-2.5 py-1 text-panel"

export function DataCard({
  file,
  runId,
  projectId,
  onOpenProducer,
}: {
  file: DataFile
  runId: string
  projectId: string
  onOpenProducer?: (job: number) => void
}) {
  const Icon = KIND_ICON[file.kind]
  const name = baseName(file.path)
  const ready = file.state === "ready"
  const chip = onOpenProducer !== undefined && file.producer !== null
  const link = useFileLink(projectId)
  const goneError: LinkError | null =
    file.state === "gone"
      ? {
          path: file.path,
          status: 404,
          code: "run_version_gone",
          detail: "The files of this run are no longer kept.",
        }
      : null

  const title = <span className="block truncate font-mono text-xs font-medium">{name}</span>

  return (
    <div
      data-run-id={runId}
      data-testid="data-card"
      className="group/card relative isolate flex flex-col overflow-hidden rounded-md border bg-card"
    >
      {!ready && <Slot file={file} />}
      {ready && <div className="aspect-2/1 rounded-t-md bg-muted/40" />}
      <div className="flex flex-col gap-1 p-2.5">
        <div className="flex items-center gap-2">
          <Icon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          {ready && file.kind === "network" ? (
            <Link
              to={tabHref({ kind: "network", path: file.path, projectId })}
              className="min-w-0 after:absolute after:inset-0"
              title={`Opens the project's current network at ${file.path}`}
            >
              {title}
            </Link>
          ) : (
            <span className="min-w-0" title={file.path}>
              {title}
            </span>
          )}
          <span className="ml-auto shrink-0 text-2xs text-muted-foreground">
            {file.size !== null ? formatBytes(file.size) : ""}
          </span>
        </div>
        <div className="flex items-center gap-2 text-2xs text-muted-foreground">
          <span className="truncate" title={dirName(file.path)}>
            {dirName(file.path) || "."}
          </span>
          <span className="ml-auto shrink-0">{file.gist}</span>
        </div>
        {(chip || file.current) && (
          <div className="flex items-center gap-1.5">
            {chip && (
              <Badge
                variant="outline"
                render={<button type="button" />}
                className="relative z-raised w-fit cursor-pointer"
                onClick={() => onOpenProducer!(file.producer!)}
              >
                job {file.producer}
              </Badge>
            )}
            {file.current && (
              <Badge
                variant="muted"
                title="No version of this run is kept: these are the current files, which a later run may have rewritten."
              >
                current files
              </Badge>
            )}
          </div>
        )}
      </div>
      {goneError && (
        <LinkErrorNotice
          error={goneError}
          projectId={projectId}
          onOpenCurrent={() => void link.open(file.path, { at: "", as: "download" })}
          className={NOTICE_CLASS}
        />
      )}
      {/* A gone card keeps its own notice, so a failed current-file request adds one. */}
      {link.error && !(goneError && isRunVersionGone(link.error)) && (
        <LinkErrorNotice
          error={link.error}
          projectId={projectId}
          onOpenCurrent={link.openCurrent}
          className={NOTICE_CLASS}
        />
      )}
      {ready && (
        <div className="absolute top-1.5 right-1.5 z-raised flex gap-1 opacity-0 transition-opacity group-focus-within/card:opacity-100 group-hover/card:opacity-100">
          <Button
            size="sm"
            variant="secondary"
            className="h-7"
            onClick={() => link.open(file.path, { at: `run:${runId}`, as: "download" })}
          >
            <Download className="size-3.5" />
            Download
          </Button>
        </div>
      )}
    </div>
  )
}
