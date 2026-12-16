/**
 * The project workdir as a lazily loaded tree, one listing query per expanded directory.
 */
import { useState } from "react"
import { ChevronRight, Download, FileText, Folder } from "lucide-react"
import { Collapsible, CollapsibleContent } from "@/components/ui/collapsible"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { Spinner } from "@/components/ui/spinner"
import { EmptyList, Row } from "@/components/list-rows"
import { formatBytes } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useWorkdirDir } from "@/lib/api/queries"
import type { WorkdirEntry } from "@/lib/api/types"
import { fileHref } from "@/lib/api/project-files"

/** The chevron's box, shared by a file row's spacer so file and folder names line up. */
const CHEVRON_SLOT = "size-3 shrink-0"

function FileRow({ file, tree }: { file: WorkdirEntry; tree: Tree }) {
  return (
    <Row
      icon={<FileText className="size-3.5 shrink-0 text-muted-foreground" />}
      label={<span className="font-mono text-xs">{file.name}</span>}
      title={file.path}
      leading={<span aria-hidden className={CHEVRON_SLOT} />}
      trailing={
        <span className="shrink-0 text-2xs text-muted-foreground">
          {formatBytes(file.size ?? 0)}
        </span>
      }
      menu={{
        label: `Actions for ${file.name}`,
        content: (
          <DropdownMenuItem
            render={<a download href={fileHref(tree.projectId, file.path, { as: "download" })} />}
          >
            <Download className="size-4" />
            Download
          </DropdownMenuItem>
        ),
      }}
    />
  )
}

/** The state a tree holds locally, threaded down to every branch. */
interface Tree {
  projectId: string
  openPaths: string[]
  toggle: (path: string) => void
}

function DirBranch({
  dir,
  projectId,
  live,
  tree,
}: {
  dir: WorkdirEntry
  projectId: string
  live: boolean
  tree: Tree
}) {
  const open = tree.openPaths.includes(dir.path)
  return (
    <Collapsible open={open}>
      <Row
        leading={
          <ChevronRight
            className={cn(
              CHEVRON_SLOT,
              "text-muted-foreground transition-transform",
              open && "rotate-90",
            )}
          />
        }
        icon={<Folder className="size-3.5 shrink-0 text-muted-foreground" />}
        label={<span className="font-mono text-xs">{dir.name}</span>}
        title={dir.path}
        onClick={() => tree.toggle(dir.path)}
        expanded={open}
        menu={{
          label: `Actions for ${dir.name}`,
          content: (
            <DropdownMenuItem
              render={<a download href={fileHref(tree.projectId, dir.path, { as: "zip" })} />}
            >
              <Download className="size-4" />
              Download folder
            </DropdownMenuItem>
          ),
        }}
      />
      <CollapsibleContent className="pl-3">
        {/* Mounted only while open, so a closed directory's query never polls. */}
        {open && <DirNode projectId={projectId} path={dir.path} live={live} tree={tree} />}
      </CollapsibleContent>
    </Collapsible>
  )
}

function DirNode({
  projectId,
  path,
  live,
  tree,
}: {
  projectId: string
  path: string
  live: boolean
  tree: Tree
}) {
  const { data, isLoading } = useWorkdirDir(projectId, path, live)

  if (isLoading) return <Spinner className="py-2" />

  if (!data || data.entries.length === 0)
    return <EmptyList>{path === "" ? "No files yet." : "Empty"}</EmptyList>

  return (
    <>
      {data.entries.map((entry) =>
        entry.kind === "dir" ? (
          <DirBranch key={entry.path} dir={entry} projectId={projectId} live={live} tree={tree} />
        ) : (
          <FileRow key={entry.path} file={entry} tree={tree} />
        ),
      )}
    </>
  )
}

export function WorkdirTree({
  projectId,
  live = false,
}: {
  projectId: string | undefined
  live?: boolean
}) {
  const [openPaths, setOpenPaths] = useState<string[]>([])
  const tree: Tree = {
    projectId: projectId!,
    openPaths,
    toggle: (path) =>
      setOpenPaths((prev) =>
        prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path],
      ),
  }

  if (!projectId) return <EmptyList>No files yet.</EmptyList>

  return (
    <div className="flex flex-col">
      <DirNode projectId={projectId} path="" live={live} tree={tree} />
    </div>
  )
}
