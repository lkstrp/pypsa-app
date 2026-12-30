/** The data card's model: what kind a workdir path is and what state its file is in. */
import { useMemo } from "react"
import { useQueries } from "@tanstack/react-query"
import {
  gated,
  useProjectNetworks,
  projectFilesQuery,
  useRereadOnSettled,
  workdirPollInterval,
} from "@/lib/api/queries"
import { ApiError, isNotFound } from "@/lib/api/errors"
import type { RunDelivery, RunJob, WorkdirEntry } from "@/lib/api/types"
import { dirName, fileKind, KIND_LABEL, type FileKind } from "@/lib/file-kind"

/** `gone`: the server no longer keeps the run's version of the files, only the current ones. */
type CardState = "ready" | "not_produced" | "pending" | "missing" | "gone"

/** A run's job graph can name any number of directories, so only the first ones are read. */
const MAX_DIRS = 30

export interface DataFile {
  path: string
  kind: FileKind
  /** `null`: the file's directory was not read. */
  state: CardState | null
  size: number | null
  /** The snakemake job id that writes this file, when the run knows one. */
  producer: number | null
  gist: string
  /** No version of the settled run is kept, so the listing read the current files,
   * which a later run may have rewritten. */
  current: boolean
  /** A directory output has no file tab to open. */
  directory: boolean
}

const isVersionGone = (error: unknown) =>
  error instanceof ApiError && error.status === 404 && error.code === "run_version_gone"

function stateOf(
  entry: WorkdirEntry | undefined,
  producer: RunJob | undefined,
  live: boolean,
): CardState {
  if (entry) {
    return "ready"
  }
  if (producer?.status === "FAILED") return "not_produced"
  if (producer?.status === "QUEUED" || producer?.status === "RUNNING") {
    // Once the run is over, a producer that never finished never will: same as a failed one.
    return live ? "pending" : "not_produced"
  }
  return "missing"
}

/** The paths the project lists as ready networks. */
export function useNetworkPaths(projectId: string | undefined): ReadonlySet<string> {
  const { data: listing } = useProjectNetworks(projectId)
  return useMemo(
    () => new Set((listing?.data ?? []).filter((n) => n.state === "ready").map((n) => n.path)),
    [listing],
  )
}

/** The cards' data for `paths`, one shared query per distinct directory up to `MAX_DIRS`.
 * A path's producer is the job in `jobs` that lists it among its outputs. `delivery` is the
 * run's flag, false while its snapshot is not yet the project's version. */
export function useDataFiles(
  projectId: string | undefined,
  paths: string[],
  opts: { jobs: RunJob[]; live: boolean; delivery?: RunDelivery; runId: string },
): DataFile[] {
  const { jobs, live, delivery, runId } = opts
  const at = `run:${runId}`
  const producerOf = useMemo(() => {
    const map = new Map<string, RunJob>()
    for (const j of jobs) for (const path of j.outputs ?? []) map.set(path, j)
    return map
  }, [jobs])
  useRereadOnSettled(projectId, live, delivery === "pending")
  const networkPaths = useNetworkPaths(projectId)
  const dirs = useMemo(() => [...new Set(paths.map(dirName))].slice(0, MAX_DIRS), [paths])
  const listings = useQueries({
    queries: dirs.map((dir) => ({
      ...projectFilesQuery(projectId, dir, at),
      refetchInterval: workdirPollInterval(live, dirs.length),
      ...gated(projectFilesQuery(projectId, dir, at)),
      // A directory no job has written yet answers 404, which reads as empty here. A dropped
      // run version also answers 404 but is read off the query's error as the `gone` state.
      throwOnError: (error: Error, query: { state: { data: unknown } }) =>
        !isNotFound(error) && query.state.data === undefined,
    })),
  })
  const entries = new Map<string, WorkdirEntry>()
  const goneDirs = new Set(dirs.filter((_, i) => isVersionGone(listings[i]?.error)))
  // A dropped version overrides whatever the cache still holds for its directory.
  listings.forEach((q, i) => {
    if (goneDirs.has(dirs[i])) return
    for (const e of q.data?.entries ?? []) entries.set(e.path, e)
  })
  // A live run's current files are its own output, so only a settled run is marked. A gone
  // directory's cached listing still names its old source, which no longer holds.
  const currentDirs = new Set(
    live ? [] : dirs.filter((d, i) => !goneDirs.has(d) && listings[i]?.data?.source === "current"),
  )

  const readDirs = new Set(dirs)

  return paths.map((path) => {
    const kind = fileKind(path, networkPaths)
    const entry = entries.get(path)
    const producerJob = producerOf.get(path)
    let state: CardState | null = null
    if (readDirs.has(dirName(path))) {
      state = !entry && goneDirs.has(dirName(path)) ? "gone" : stateOf(entry, producerJob, live)
    }
    const size = entry?.size ?? null
    return {
      path,
      kind,
      state,
      size,
      producer: producerJob?.snakemake_job_id ?? null,
      gist: KIND_LABEL[kind],
      current: currentDirs.has(dirName(path)),
      directory: entry?.kind === "dir",
    }
  })
}
