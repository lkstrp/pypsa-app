/**
 * Networks of a project, keyed by project-relative record path, their components,
 * and the map geometry.
 */
import { useEffect } from "react"
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import type { paths } from "../schema"
import { api, unwrap } from "../client"
import { ApiError, isRefusal } from "../errors"
import type {
  MapTarget,
  NetworkEntry,
  ProjectNetworkListResponse,
  SourceEntry,
  Step,
} from "../types"
import { gated, showApiError, type ReadOptions } from "./shared"

/** The version a cached read of a record is keyed on; null while the record has none. */
type Version = string | null

/**
 * Cache options of a record read. Every file the record has while it has no version shares one
 * key, so its content is dropped once nothing shows it.
 */
export const cacheOf = (version: Version) => (version === null ? { gcTime: 0 } : {})

export const networkKeys = {
  /** A project's network listing. */
  list: (projectId: string | undefined) => ["project-networks", projectId] as const,
  /** Every network read of one project, for dropping a whole project's caches. */
  project: (projectId: string | undefined) => ["network-data", projectId] as const,
  /** Every read of one record across its versions, for dropping a deleted record's caches. */
  record: (projectId: string | undefined, path: string | undefined) =>
    ["network-data", projectId, path] as const,
  /** Every read of one version of one network record; a reconversion moves `version`, so it gets a fresh key. */
  data: (projectId: string | undefined, path: string | undefined, version: Version) =>
    ["network-data", projectId, path, version] as const,
  detail: (projectId: string | undefined, path: string | undefined, version: Version) =>
    [...networkKeys.data(projectId, path, version), "detail"] as const,
  components: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    component: string | undefined,
    params: ComponentParams,
  ) => [...networkKeys.data(projectId, path, version), "components", component, params] as const,
  mapGeo: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    carrier: string | undefined,
  ) => [...networkKeys.data(projectId, path, version), "map-geo", carrier ?? ""] as const,
  mapSnapshots: (projectId: string | undefined, path: string | undefined, version: Version) =>
    [...networkKeys.data(projectId, path, version), "map-snapshots"] as const,
  mapSources: (
    projectId: string | undefined,
    path: string | undefined,
    version: Version,
    carrier: string | undefined,
  ) => [...networkKeys.data(projectId, path, version), "map-sources", carrier ?? ""] as const,
  /** One source's values at one step and window, the whole request as one hashed object. */
  mapValues: (params: MapValuesKey) =>
    [
      ...networkKeys.data(params.projectId, params.path, params.version),
      "map-values",
      params,
    ] as const,
}

/** How often the listing and a detail refetch while a network is still converting. */
const CONVERTING_POLL_MS = 2000

export const projectNetworksQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: networkKeys.list(projectId),
    queryFn: async ({ signal }): Promise<ProjectNetworkListResponse> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks", {
          signal,
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
    staleTime: 10_000,
  })

/** A project's networks, one entry per record or pending source file. Polls while any entry converts. */
export function useProjectNetworks(
  projectId: string | undefined,
  { refetchInterval: interval, ...opts }: ReadOptions & { refetchInterval?: number } = {},
) {
  const query = projectNetworksQuery(projectId)
  return useQuery({
    ...query,
    refetchInterval: (q) =>
      q.state.data?.data.some((n) => n.state === "converting")
        ? CONVERTING_POLL_MS
        : (interval ?? false),
    ...gated(query, opts),
  })
}

/** One entry of a project's listing, or undefined while it loads or when the path names none. */
export function useProjectNetwork(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
): NetworkEntry | undefined {
  const { data } = useProjectNetworks(projectId, opts)
  return data?.data.find((n) => n.path === path)
}

/**
 * The listing's view of one record: its `version` keys every read of the record,
 * and the reads wait for the listing, so a reconverted record fetches under a new
 * key instead of showing its old content. A failed listing throws from the read's
 * own component (or not, with `throwOnError: false`), since the gated read would
 * otherwise sit idle with no error.
 */
export function useRecordVersion(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
) {
  const listing = useProjectNetworks(
    projectId,
    opts?.throwOnError === undefined ? undefined : { throwOnError: opts.throwOnError },
  )
  const version = listing.data?.data.find((n) => n.path === path)?.version ?? null
  return { ready: listing.isSuccess, version }
}

export const networkDetailQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
) =>
  queryOptions({
    queryKey: networkKeys.detail(projectId, path, version),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/detail", {
          signal,
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: 60_000,
    ...cacheOf(version),
  })

/** One record's detail, whose read asks for an `available` network's conversion. */
export function useNetworkDetail(
  projectId: string | undefined,
  path: string | undefined,
  opts?: ReadOptions,
) {
  const qc = useQueryClient()
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const listed = useProjectNetwork(projectId, path, { throwOnError: false })?.state
  const query = networkDetailQuery(projectId, path, version)
  const detail = useQuery({
    ...query,
    refetchInterval: (q) =>
      q.state.data?.state === "converting" && !isRefusal(q.state.error)
        ? CONVERTING_POLL_MS
        : false,
    ...gated(query, opts, ready),
  })
  const state = detail.data?.state
  useEffect(() => {
    if (state && listed && state !== listed) {
      qc.invalidateQueries({ queryKey: networkKeys.list(projectId) })
      // A failed detail does not poll, so a replaced file is asked for from here.
      if (state === "failed") {
        qc.invalidateQueries({ queryKey: networkKeys.detail(projectId, path, version) })
      }
    }
  }, [qc, projectId, path, version, state, listed])
  return detail
}

/**
 * The conversion state of an opened network, `undefined` until either read answers.
 * A failed first read throws to the boundary, and so does a refused poll.
 */
export function useOpenedNetwork(projectId: string | undefined, path: string | undefined) {
  const { data, error, isFetching } = useNetworkDetail(projectId, path)
  const listed = useProjectNetwork(projectId, path, { throwOnError: false })
  // A refused poll keeps its old answer; not while fetching, so a retry gets to ask.
  if (data && data.state !== "ready" && !isFetching && isRefusal(error)) throw error
  // The listing answers while the detail of a new version loads.
  return { state: data?.state ?? listed?.state, conversionError: data?.error ?? listed?.error }
}

/**
 * Delete an uploaded record. Workflow-produced and converted records follow
 * their source, so the sidebar offers this on uploads only.
 */
export function useDeleteNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ projectId, path }: { projectId: string; path: string }) =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}/networks", {
          params: { path: { project_id: projectId }, query: { path } },
        }),
      ),
    onSuccess: (_data, { projectId, path }) => {
      toast.success("Network deleted")
      qc.invalidateQueries({ queryKey: networkKeys.list(projectId) })
      qc.resetQueries({ queryKey: networkKeys.record(projectId, path) })
    },
    onError: showApiError,
  })
}

/** The file to upload and the project it lands in. */
export type UploadSource = { file: File; projectId: string }

/**
 * The POST answers 202 with the converting entry, and the listing's converting
 * poll carries it from there.
 */
export function useUploadNetwork() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (source: UploadSource): Promise<NetworkEntry> => {
      const form = new FormData()
      form.append("file", source.file)
      return unwrap(
        // The generated type describes the multipart field, not the FormData
        // carrying it; openapi-fetch passes a FormData body through untouched.
        await api.POST("/api/v1/projects/{project_id}/networks/upload", {
          params: { path: { project_id: source.projectId } },
          body: form as unknown as { file: string },
        }),
      )
    },
    onSuccess: (entry, source) => {
      qc.invalidateQueries({ queryKey: networkKeys.list(source.projectId) })
      // No "Open network" action: the record path is unknown until the
      // reconcile publishes it.
      toast.success("Import started", {
        description: `${entry.name} is converting; it appears in the Explorer when ready.`,
      })
    },
    onError: showApiError,
  })
}

// ---------- Reads of a network that is being converted ----------

/** The error body of the chart routes, typed here because the OpenAPI schema omits it. */
export interface DoorErrorBody {
  detail: string
  /** Branch on this, not on `code`. */
  state: string
  /** The file the answer is about, on a chart render's refusal. */
  path?: string | null
  size?: number | null
  run_id?: string | null
  code?: string | null
}

/** How often a render re-asks while its file is live or being converted. */
export const LIVE_POLL_MS = 3000

/** How often a render over the rate limit re-asks. */
const RATE_LIMITED_POLL_MS = 30_000

/** Whether a read was refused because its network is being converted. */
export const isConverting = (error: unknown) => fileState(error)?.state === "converting"

/**
 * When a refused read is asked again, false for a refusal that stays. While the cached listing
 * has the network converting the read waits, as each render spends the expensive-route limit.
 */
export function refusalPollMs(
  qc: QueryClient,
  projectId: string | undefined,
  error: unknown,
  pollMs: number = LIVE_POLL_MS,
): number | false {
  if (error instanceof ApiError && error.status === 429) return RATE_LIMITED_POLL_MS
  const refusal = fileState(error)
  if (refusal?.state === "live") return pollMs
  if (refusal?.state !== "converting") return false
  const listing = qc.getQueryData(projectNetworksQuery(projectId).queryKey)
  const waits = listing?.data.some((n) => n.path === refusal.path && n.state === "converting")
  return waits ? false : pollMs
}

/** Keeps the listing fresh while a read waits for a conversion, which `refusalPollMs` reads. */
export function useConversionWait(projectId: string | undefined, waiting: boolean): void {
  const qc = useQueryClient()
  const listing = useProjectNetworks(projectId, {
    enabled: waiting,
    throwOnError: false,
    refetchInterval: LIVE_POLL_MS,
  })
  // Read, so a moved listing renders the caller and its interval is computed again.
  void listing.data
  useEffect(() => {
    if (!waiting) return
    void qc.invalidateQueries({ queryKey: networkKeys.list(projectId) }, { cancelRefetch: false })
  }, [qc, projectId, waiting])
}

/** The files door's answer when a render's file is not present, null for any other error. */
export function fileState(error: unknown): DoorErrorBody | null {
  if (!(error instanceof ApiError) || typeof error.body.state !== "string") return null
  return error.body as unknown as DoorErrorBody
}

// ---------- Components ----------

export interface ComponentParams {
  offset?: number
  limit?: number
  sort_by?: string
  sort_dir?: "asc" | "desc"
  search?: string
  /** Exact index match, for looking up one known element. */
  name_eq?: string
}

export const componentDataQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  component: string | undefined,
  params: ComponentParams,
) =>
  queryOptions({
    queryKey: networkKeys.components(projectId, path, version, component, params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/components/{component_name}", {
          signal,
          params: {
            path: { project_id: projectId!, component_name: component! },
            query: { ...params, path: path! },
          },
        }),
      ),
    enabled: !!projectId && !!path && !!component,
    staleTime: 60_000,
    ...cacheOf(version),
  })

export function useComponentData(
  projectId: string | undefined,
  path: string | undefined,
  component: string | undefined,
  params: ComponentParams,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const qc = useQueryClient()
  const query = componentDataQuery(projectId, path, version, component, params)
  const read = useQuery({
    ...query,
    placeholderData: keepPreviousData,
    refetchInterval: (q) => refusalPollMs(qc, projectId, q.state.error),
    // The network's tab shows a conversion once the listing has it, so that is no failure.
    throwOnError: (error, q) => q.state.data === undefined && !isConverting(error),
    ...gated(query, opts, ready),
  })
  const converting = isConverting(read.error)
  useConversionWait(projectId, converting)
  return {
    data: read.data,
    error: read.error,
    isFetching: read.isFetching,
    isPlaceholderData: read.isPlaceholderData,
    // A converting network has no rows yet, which must not read as an empty table.
    isLoading: read.isLoading || converting,
  }
}

// ---------- Map ----------

/**
 * One bus carrier's locations and branches for the map. Cached forever
 * per carrier, like useRunConfig, since the record behind it never changes
 * shape mid-session, so a stale cache is never wrong, only refetched by
 * carrier switches and cache eviction.
 */
export const mapGeoQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  carrier: string | undefined,
) =>
  queryOptions({
    queryKey: networkKeys.mapGeo(projectId, path, version, carrier),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map", {
          signal,
          params: {
            path: { project_id: projectId! },
            query: { path: path!, carrier: carrier || undefined },
          },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
    ...cacheOf(version),
  })

export function useMapGeo(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = mapGeoQuery(projectId, path, version, carrier)
  return useQuery({ ...query, ...gated(query, opts, ready) })
}

/**
 * The whole snapshot axis for the map's time strip, raw snapshots plus
 * the horizon, cached forever like useMapGeo - the axis itself never changes
 * shape mid-session.
 */
export const mapSnapshotsQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
) =>
  queryOptions({
    queryKey: networkKeys.mapSnapshots(projectId, path, version),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/snapshots", {
          signal,
          params: { path: { project_id: projectId! }, query: { path: path! } },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
    ...cacheOf(version),
  })

type ValuesQuery = NonNullable<
  paths["/api/v1/projects/{project_id}/networks/map/values"]["get"]["parameters"]["query"]
>
/** Inclusive start, exclusive end, in the record's own timestamp or position string form. */
export interface TimeWindow {
  start: NonNullable<ValuesQuery["start"]>
  end: NonNullable<ValuesQuery["end"]>
}

/** Everything one `map/values` request varies on; `networkKeys.mapValues` hashes it whole. */
export interface MapValuesKey {
  projectId: string | undefined
  path: string | undefined
  version: Version
  /** The carrier a statistic is keyed on; an attribute has none. */
  carrier: string | undefined
  target: MapTarget
  source: Pick<SourceEntry, "ref" | "kind"> | undefined
  step: Step | undefined
  window: TimeWindow | null
}

export const networkMapSourcesQuery = (
  projectId: string | undefined,
  path: string | undefined,
  version: Version,
  carrier: string | undefined,
) =>
  queryOptions({
    queryKey: networkKeys.mapSources(projectId, path, version, carrier),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/sources", {
          signal,
          params: {
            path: { project_id: projectId! },
            query: { path: path!, carrier: carrier || undefined },
          },
        }),
      ),
    enabled: !!projectId && !!path,
    staleTime: Infinity,
    ...cacheOf(version),
  })

/** The map source catalog for one network and bus carrier, cached forever like `useMapGeo`. */
export function useNetworkMapSources(
  projectId: string | undefined,
  path: string | undefined,
  carrier: string | undefined,
  opts?: ReadOptions,
) {
  const { ready, version } = useRecordVersion(projectId, path, opts)
  const query = networkMapSourcesQuery(projectId, path, version, carrier)
  return useQuery({ ...query, ...gated(query, opts, ready) })
}

export const mapValuesQuery = (
  params: MapValuesKey,
  target: MapTarget,
  step: Step | undefined,
  window: TimeWindow | null,
) =>
  queryOptions({
    queryKey: networkKeys.mapValues(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/networks/map/values", {
          signal,
          params: {
            path: { project_id: params.projectId! },
            query: {
              path: params.path!,
              carrier: params.carrier,
              target,
              source: params.source!.ref,
              step,
              start: window?.start,
              end: window?.end,
            },
          },
        }),
      ),
    enabled: !!params.projectId && !!params.path && !!params.source,
    staleTime: Infinity,
    ...cacheOf(params.version),
  })
