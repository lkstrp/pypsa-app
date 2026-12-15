/** The data card's model: what kind a workdir path is and what state its file is in. */
import { useEffect, useMemo, useRef } from "react"
import { useQueries, useQueryClient } from "@tanstack/react-query"
import {
  gated,
  useProjectNetworks,
  projectFilesQuery,
  projectKeys,
  workdirPollInterval,
} from "@/lib/api/queries"
import { ApiError, isNotFound } from "@/lib/api/errors"
import type { RunJob, WorkdirEntry } from "@/lib/api/types"

export type FileKind = "network" | "grid" | "geometry" | "table" | "figure" | "log" | "other"
/** `gone`: the server no longer keeps the run's version of the files, only the current ones. */
export type CardState = "ready" | "not_produced" | "pending" | "missing" | "gone"

export interface DataFile {
  path: string
  kind: FileKind
  state: CardState
  size: number | null
  /** The snakemake job id that writes this file, when the run knows one. */
  producer: number | null
  gist: string
  /** No version of the settled run is kept, so the listing read the current files,
   * which a later run may have rewritten. */
  current: boolean
}

const isVersionGone = (error: unknown) =>
  error instanceof ApiError && error.status === 404 && error.code === "run_version_gone"

export const dirName = (path: string) => path.split("/").slice(0, -1).join("/")
export const baseName = (path: string) => path.split("/").at(-1) ?? path

const GEOMETRY_DIRS = new Set(["shapes", "geo"])

export function fileKind(path: string, networkPaths: ReadonlySet<string>): FileKind {
  if (networkPaths.has(path)) return "network"
  const parts = path.toLowerCase().split("/")
  const name = parts.at(-1) ?? ""
  const ext = name.includes(".") ? name.slice(name.lastIndexOf(".") + 1) : ""
  const underGeo = parts.slice(0, -1).some((p) => GEOMETRY_DIRS.has(p))
  if (underGeo && ["geojson", "gpkg", "shp", "parquet"].includes(ext)) return "geometry"
  if (["nc", "zarr", "tif"].includes(ext)) return "grid"
  if (["csv", "parquet", "xlsx"].includes(ext)) return "table"
  if (["png", "svg", "pdf", "html"].includes(ext)) return "figure"
  if (ext === "log") return "log"
  return "other"
}

const KIND_LABEL: Record<FileKind, string> = {
  network: "Network",
  grid: "Grid",
  geometry: "Geometry",
  table: "Table",
  figure: "Figure",
  log: "Log",
  other: "File",
}

export const kindLabel = (kind: FileKind) => KIND_LABEL[kind]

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

/** The cards' data for `paths`: one shared directory query per distinct directory.
 * A path's producer is the job in `jobs` that lists it among its outputs. `published` is the
 * run's flag, false while its snapshot is not yet the project's version. */
export function useDataFiles(
  projectId: string | undefined,
  paths: string[],
  opts: { jobs: RunJob[]; live: boolean; published?: boolean | null; runId: string },
): DataFile[] {
  const { jobs, live, published, runId } = opts
  const at = `run:${runId}`
  const producerOf = useMemo(() => {
    const map = new Map<string, RunJob>()
    for (const j of jobs) for (const path of j.outputs ?? []) map.set(path, j)
    return map
  }, [jobs])
  // Polling stops at terminal, but the settled listing may differ (source, files): reread it
  // once, and again when a terminal run's pending publication lands.
  const queryClient = useQueryClient()
  const wasLive = useRef(live)
  const wasUnpublished = useRef(published === false)
  useEffect(() => {
    const ended = wasLive.current && !live
    const landed = wasUnpublished.current && published === true
    if ((ended || landed) && projectId) {
      void queryClient.invalidateQueries({ queryKey: projectKeys.workdirRoot(projectId) })
    }
    wasLive.current = live
    wasUnpublished.current = published === false
  }, [live, published, projectId, queryClient])
  const { data: listing } = useProjectNetworks(projectId)
  const networkPaths = useMemo(
    () => new Set((listing?.data ?? []).filter((n) => n.state === "ready").map((n) => n.path)),
    [listing],
  )
  const dirs = useMemo(() => [...new Set(paths.map(dirName))], [paths])
  const listings = useQueries({
    queries: dirs.map((dir) => ({
      ...projectFilesQuery(projectId, dir, at),
      refetchInterval: workdirPollInterval(live),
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

  return paths.map((path) => {
    const kind = fileKind(path, networkPaths)
    const entry = entries.get(path)
    const producerJob = producerOf.get(path)
    const state = !entry && goneDirs.has(dirName(path)) ? "gone" : stateOf(entry, producerJob, live)
    const size = entry?.size ?? null
    return {
      path,
      kind,
      state,
      size,
      producer: producerJob?.snakemake_job_id ?? null,
      gist: KIND_LABEL[kind],
      current: currentDirs.has(dirName(path)),
    }
  })
}
