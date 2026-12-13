/**
 * The project workdir as a lazily loaded tree. Each directory is one backend
 * listing, fetched by a query that mounts only while the directory is expanded,
 * so a live mount polls exactly what is on screen. Expansion is local state
 * held by the mounted tree, so two mounted trees never share it and neither
 * survives unmount. Every download mints a link first, and a refusal shows the
 * server's message as one line under the row.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { ChevronRight, Download, FileText, Folder } from "lucide-react"
import { Collapsible, CollapsibleContent } from "@/components/ui/collapsible"
import { DropdownMenuItem } from "@/components/ui/dropdown-menu"
import { LinkErrorNotice } from "@/components/references/file-link"
import { Spinner } from "@/components/ui/spinner"
import { EmptyList, Row } from "@/components/list-rows"
import { formatBytes } from "@/lib/format"
import { cn } from "@/lib/utils"
import { useRefetchWorkdirDir, useWorkdirDir } from "@/lib/api/queries"
import type { WorkdirEntry } from "@/lib/api/types"
import { downloadFile, linkErrorText, type LinkError } from "@/lib/api/project-files"

/** The chevron's box, shared by a file row's spacer so file and folder names line up. */
const CHEVRON_SLOT = "size-3 shrink-0"

/** The directory holding `path`, `""` for a root entry. */
const parentOf = (path: string) => path.split("/").slice(0, -1).join("/")

/** The mint's answer to a download, shown under the row it was asked for. */
export interface Answer {
  path: string
  error: LinkError
  /** The row itself has left the listing, so the answer names what it was about. */
  gone?: boolean
}

/** The server says the entry has left the tree, so its answer outlives the row. */
const isGone = (error: LinkError) => error.status === 404

/** The answer in words, sized from the error and never from a setting. */
function answerText(answer: Answer) {
  if (isGone(answer.error))
    return answer.gone
      ? `${answer.path.split("/").at(-1)} is no longer available.`
      : "No longer available."
  return linkErrorText(answer.error)
}

export function RowAnswer({ answer, projectId }: { answer: Answer; projectId: string }) {
  return <LinkErrorNotice error={answer.error} projectId={projectId} text={answerText(answer)} />
}

function FileRow({ file, tree }: { file: WorkdirEntry; tree: Tree }) {
  const answer = tree.answer?.path === file.path ? tree.answer : null
  useForgetOnUnmount(tree, file.path)
  return (
    <>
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
            <DropdownMenuItem onClick={() => tree.download(file)}>
              <Download className="size-4" />
              Download
            </DropdownMenuItem>
          ),
        }}
      />
      {answer && <RowAnswer answer={answer} projectId={tree.projectId} />}
    </>
  )
}

/** The state a tree holds locally, threaded down to every branch. */
interface Tree {
  projectId: string
  openPaths: string[]
  toggle: (path: string) => void
  /** The one answer on screen, under the row whose path it carries. */
  answer: Answer | null
  /** Mint a link for an entry, then start the download or show its answer. */
  download: (entry: WorkdirEntry) => void
  /** Drop the answer under `path`, unless it reports that row gone. */
  forget: (path: string) => void
}

/** A row that leaves the screen takes its answer with it. */
function useForgetOnUnmount(tree: Tree, path: string) {
  const { forget } = tree
  useEffect(() => () => forget(path), [forget, path])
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
  const answer = tree.answer?.path === dir.path ? tree.answer : null
  useForgetOnUnmount(tree, dir.path)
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
            <DropdownMenuItem onClick={() => tree.download(dir)}>
              <Download className="size-4" />
              Download folder
            </DropdownMenuItem>
          ),
        }}
      />
      {answer && <RowAnswer answer={answer} projectId={tree.projectId} />}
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

  // A missing answer outlives its row once the refetched listing drops it.
  const { answer } = tree
  const gone =
    answer &&
    isGone(answer.error) &&
    parentOf(answer.path) === path &&
    !data?.entries.some((e) => e.path === answer.path) ? (
      <RowAnswer answer={{ ...answer, gone: true }} projectId={projectId} />
    ) : null

  if (!data || data.entries.length === 0)
    return (
      <>
        <EmptyList>{path === "" ? "No files yet." : "Empty"}</EmptyList>
        {gone}
      </>
    )

  return (
    <>
      {data.entries.map((entry) =>
        entry.kind === "dir" ? (
          <DirBranch key={entry.path} dir={entry} projectId={projectId} live={live} tree={tree} />
        ) : (
          <FileRow key={entry.path} file={entry} tree={tree} />
        ),
      )}
      {gone}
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
  const [answer, setAnswer] = useState<Answer | null>(null)
  const refetchDir = useRefetchWorkdirDir(projectId)
  // Each download bumps this, so a slower earlier mint never lands its answer.
  const latest = useRef(0)
  const forget = useCallback(
    (path: string) =>
      setAnswer((prev) => (prev?.path === path && !isGone(prev.error) ? null : prev)),
    [],
  )

  const run = useCallback(
    async (path: string, zip: boolean) => {
      if (!projectId) return
      const ticket = ++latest.current
      setAnswer(null)
      const error = await downloadFile(projectId, path, { zip })
      if (ticket !== latest.current || !error) return
      setAnswer({ path, error })
      if (isGone(error)) void refetchDir(parentOf(path))
    },
    [projectId, refetchDir],
  )

  const tree = useMemo<Tree>(
    () => ({
      projectId: projectId!,
      openPaths,
      answer,
      forget,
      toggle: (path) => {
        // Toggling a folder is the next action on its row and on every row inside it.
        if (answer && (answer.path === path || answer.path.startsWith(`${path}/`))) setAnswer(null)
        setOpenPaths((prev) =>
          prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path],
        )
      },
      download: (entry) => void run(entry.path, entry.kind === "dir"),
    }),
    [projectId, openPaths, answer, run, forget],
  )

  if (!projectId) return <EmptyList>No files yet.</EmptyList>

  return (
    <div className="flex flex-col">
      <DirNode projectId={projectId} path="" live={live} tree={tree} />
    </div>
  )
}
