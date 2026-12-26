/** One line about the current file: path, size, kind and Download. */
import { Download } from "lucide-react"
import { Button } from "@/components/ui/button"
import { fileHref } from "@/lib/api/project-files"
import { useProjectNetworks } from "@/lib/api/queries"
import type { WorkdirEntry } from "@/lib/api/types"
import { fileKind, KIND_ICON, KIND_LABEL } from "@/lib/file-kind"
import { formatBytes } from "@/lib/format"

export function DownloadButton({ projectId, path }: { projectId: string; path: string }) {
  return (
    <Button
      size="sm"
      variant="outline"
      className="shrink-0 max-md:min-h-11"
      render={<a download href={fileHref(projectId, path, { as: "download" })} />}
    >
      <Download className="size-3.5" />
      Download
    </Button>
  )
}

export function FileFacts({ projectId, entry }: { projectId: string; entry: WorkdirEntry }) {
  const { data: networks } = useProjectNetworks(projectId, { throwOnError: false })
  const ready = (networks?.data ?? []).filter((n) => n.state === "ready").map((n) => n.path)
  const kind = fileKind(entry.path, new Set(ready))
  const Icon = KIND_ICON[kind]
  const size = formatBytes(entry.size)
  return (
    <div className="flex items-center gap-3 text-xs text-muted-foreground">
      <Icon className="size-3.5 shrink-0" aria-hidden />
      <div className="flex min-w-0 gap-1.5" title={`${entry.path} · ${size} · ${KIND_LABEL[kind]}`}>
        <span className="truncate font-mono text-foreground">{entry.path}</span>
        <span className="shrink-0">
          <span className="mr-1.5">·</span>
          {size}
        </span>
        <span className="shrink-0">
          <span className="mr-1.5">·</span>
          {KIND_LABEL[kind]}
        </span>
      </div>
      <span className="ml-auto">
        <DownloadButton projectId={projectId} path={entry.path} />
      </span>
    </div>
  )
}
