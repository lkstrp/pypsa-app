/**
 * Projects: their metadata, workflow diffs, and membership.
 */
import {
  keepPreviousData,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query"
import { toast } from "sonner"
import { useNavigate } from "react-router"
import { ROLE_LABEL } from "@/lib/roles"
import type { paths } from "../schema"
import { api, unwrap, unwrapVoid } from "../client"
import type {
  MemberLookupResponse,
  ProjectCreate,
  ProjectMemberListResponse,
  ProjectMemberResponse,
  ProjectRegisterRequest,
  ProjectUpdate,
  UserPublicResponse,
} from "../types"
import { agentKeys } from "./agent"
import { networkKeys, projectNetworksQuery } from "./networks"
import { documentKeys } from "./documents"
import { invalidateRunLists } from "./runs"
import { gated, showApiError, type FilterAst, type ReadOptions } from "./shared"
import { readFileHead } from "@/lib/api/project-files"

export type ProjectListParams = NonNullable<
  paths["/api/v1/projects/"]["get"]["parameters"]["query"]
>

export const projectKeys = {
  lists: () => ["projects"] as const,
  list: (params: ProjectListParams) => ["projects", params] as const,
  /** Every per-project query, across every id: the assign menu's blast radius. */
  root: () => ["project"] as const,
  detail: (id: string | undefined) => ["project", id] as const,
  contents: (id: string | undefined) => ["project", id, "contents"] as const,
  workflow: (id: string | undefined) => ["project", id, "workflow"] as const,
  workdir: (projectId: string | undefined, path: string, at = "") =>
    ["project", projectId, "workdir", path, ...(at ? [at] : [])] as const,
  /** The whole workdir tree of one project, every directory at once. */
  workdirRoot: (projectId: string) => ["project", projectId, "workdir"] as const,
  members: (id: string | undefined) => ["project", id, "members"] as const,
  /** One search's results, nested under the member list its own invalidation also covers. */
  memberLookup: (id: string | undefined, q: string) =>
    ["project", id, "members", "lookup", q] as const,
  fsBrowse: (path: string | undefined) => ["fs-browse", path] as const,
}

const invalidateProjectLists = (qc: QueryClient) => {
  qc.invalidateQueries({ queryKey: projectKeys.lists() })
}

/** Filter value that scopes a network or run list to one project. */
export const projectFilterQ = (projectId: string) =>
  JSON.stringify({
    type: "in",
    field: "project",
    values: [projectId],
  } satisfies FilterAst)

/**
 * Params for the consumers that only need names, such as recent projects and the
 * palette. One shared cache entry rather than one per surface.
 */
export const PROJECT_NAME_LOOKUP: ProjectListParams = {
  limit: 100,
  sort_by: "name",
  sort_dir: "asc",
}

export const projectsQuery = (params: ProjectListParams = PROJECT_NAME_LOOKUP) =>
  queryOptions({
    queryKey: projectKeys.list(params),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/", {
          signal,
          params: { query: params },
        }),
      ),
    staleTime: 60_000,
  })

export function useProjects(params: ProjectListParams = PROJECT_NAME_LOOKUP, opts?: ReadOptions) {
  return useQuery({
    ...projectsQuery(params),
    placeholderData: keepPreviousData,
    ...opts,
  })
}

export const projectQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.detail(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}", {
          signal,
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 60_000,
  })

export function useProject(id: string | undefined, opts?: ReadOptions) {
  const query = projectQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

const projectContentsQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.contents(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/contents", {
          signal,
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    staleTime: 30_000,
  })

/** What a project holds, the delete's blast radius and the project outline. */
export function useProjectContents(id: string | undefined, opts?: ReadOptions) {
  const query = projectContentsQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

const projectWorkflowQuery = (id: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.workflow(id),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/workflow", {
          signal,
          params: { path: { project_id: id! } },
        }),
      ),
    enabled: !!id,
    // A fill changes the answer without any request of ours, so every mount asks again.
    staleTime: 0,
  })

/** The project's workflow status and the branch its history downloads as. */
export function useProjectWorkflow(id: string | undefined, opts?: ReadOptions) {
  const query = projectWorkflowQuery(id)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** `at` is "" for the current state, "v<N>" or "run:<id>". */
export const projectFilesQuery = (projectId: string | undefined, path: string, at = "") =>
  queryOptions({
    queryKey: projectKeys.workdir(projectId, path, at),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/files", {
          signal,
          params: { path: { project_id: projectId! }, query: { path, at } },
        }),
      ),
    enabled: !!projectId,
    staleTime: 30_000,
  })

/** The current listing of one directory. */
export function useProjectFiles(projectId: string, dir: string, opts?: ReadOptions) {
  const query = projectFilesQuery(projectId, dir)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** The start of a current file as text. Under the workdir key, so a change refetches it. */
export function useFileHead(projectId: string, path: string, limit: number, opts?: ReadOptions) {
  return useQuery({
    ...opts,
    queryKey: [...projectKeys.workdirRoot(projectId), "head", path, limit],
    queryFn: ({ signal }) => readFileHead(projectId, path, limit, signal),
    staleTime: 30_000,
  })
}

/** A run's kept version of a file against the current one. Under the workdir key. */
export function useRunFileComparison(
  projectId: string,
  path: string,
  runId: string,
  opts?: ReadOptions,
) {
  return useQuery({
    ...opts,
    queryKey: [...projectKeys.workdirRoot(projectId), "run-file", path, runId],
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/run-file", {
          signal,
          params: { path: { project_id: projectId }, query: { path, run_id: runId } },
        }),
      ),
    enabled: !!runId && (opts?.enabled ?? true),
    staleTime: 30_000,
  })
}

/** Poll while the run is live, every 5s and slower the more directories are read. */
export const workdirPollInterval = (live: boolean, dirs: number) =>
  live ? Math.max(5000, dirs * 2000) : false

/** Marks a just-created project as holding nothing, so it mounts chat-only without a loading flash. */
export function seedEmptyProject(qc: QueryClient, id: string) {
  qc.setQueryData(projectContentsQuery(id).queryKey, {
    reports: [],
    runs: [],
    sessions: [],
    other_session_count: 0,
  })
  qc.setQueryData(projectNetworksQuery(id).queryKey, { data: [] })
  // An empty list, not an unloaded one, so the assistant column does not wait on a fetch.
  qc.setQueryData(agentKeys.sessionList(projectFilterQ(id)), [])
}

export function useCreateProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectCreate) =>
      unwrap(await api.POST("/api/v1/projects/", { body })),
    onSuccess: () => {
      toast.success("Project created")
      invalidateProjectLists(qc)
    },
    onError: showApiError,
  })
}

const browseDirectoryQuery = (path: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.fsBrowse(path),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/projects/browse", {
          signal,
          params: { query: { path } },
        }),
      ),
    staleTime: 0,
  })

/**
 * Lists one directory's children for the picker, local mode only. Not cached,
 * since the filesystem changes under us. Undefined path means the working directory.
 */
export function useBrowseDirectory(path: string | undefined, opts?: ReadOptions) {
  // Keeps the previous listing on screen while the next loads, so navigating doesn't blank the picker.
  return useQuery({
    ...browseDirectoryQuery(path),
    placeholderData: keepPreviousData,
    ...opts,
  })
}

/**
 * Registers an existing checkout as a project, local mode only. Synchronous,
 * the directory must already be a git checkout, so this resolves with the
 * project straight away.
 */
export function useRegisterProject() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (body: ProjectRegisterRequest) =>
      unwrap(await api.POST("/api/v1/projects/register", { body })),
    onSuccess: (project) => {
      invalidateProjectLists(qc)
      toast.success("Project registered", {
        action: {
          label: "Open project",
          onClick: () => navigate(`/projects/${project.id}`),
        },
      })
    },
    onError: showApiError,
  })
}

/**
 * Opens a network file on this machine as a new project holding its converted
 * record, local mode only. The route is synchronous and writes nothing next to
 * the source, so this resolves with the project straight away.
 */
export function useOpenNetworkFile() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  return useMutation({
    mutationFn: async (path: string) =>
      unwrap(await api.POST("/api/v1/projects/open-file", { body: { path } })),
    onSuccess: (project) => {
      invalidateProjectLists(qc)
      toast.success("Network opened as a project", {
        action: {
          label: "Open project",
          onClick: () => navigate(`/projects/${project.id}`),
        },
      })
    },
    onError: showApiError,
  })
}

export function useUpdateProject(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: ProjectUpdate) =>
      unwrap(
        await api.PATCH("/api/v1/projects/{project_id}", {
          params: { path: { project_id: id } },
          body,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.detail(id) })
      invalidateProjectLists(qc)
      // instance_visible reaches every object in the project, so every list
      // holding one is stale too.
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: documentKeys.lists() })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
    },
    onError: showApiError,
  })
}

/**
 * Delete a project and everything in it. Every member list loses rows, so all of
 * them are invalidated rather than the project list alone.
 */
export function useDeleteProject() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}", {
          params: { path: { project_id: id } },
        }),
      ),
    onSuccess: (data, id) => {
      // The server knows whether this was a delete or an unregister, so the message comes from it.
      toast.success(data.message)
      qc.removeQueries({ queryKey: projectKeys.detail(id) })
      qc.removeQueries({ queryKey: networkKeys.list(id) })
      qc.removeQueries({ queryKey: networkKeys.project(id) })
      invalidateProjectLists(qc)
      invalidateRunLists(qc)
      qc.invalidateQueries({ queryKey: documentKeys.lists() })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
    },
    onError: showApiError,
  })
}

// ---------- Membership ----------

const invalidateMembership = (qc: ReturnType<typeof useQueryClient>, projectId: string) => {
  // members is a prefix of every memberLookup key, so this also drops cached searches.
  qc.invalidateQueries({ queryKey: projectKeys.members(projectId) })
  qc.invalidateQueries({ queryKey: projectKeys.detail(projectId) })
}

const projectMembersQuery = (projectId: string | undefined) =>
  queryOptions({
    queryKey: projectKeys.members(projectId),
    queryFn: async ({ signal }): Promise<ProjectMemberListResponse> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/members", {
          signal,
          params: { path: { project_id: projectId! } },
        }),
      ),
    enabled: !!projectId,
  })

export function useProjectMembers(projectId: string | undefined, opts?: ReadOptions) {
  const query = projectMembersQuery(projectId)
  return useQuery({ ...query, ...gated(query, opts) })
}

type AddMemberBody = NonNullable<
  paths["/api/v1/projects/{project_id}/members"]["post"]["requestBody"]
>["content"]["application/json"]
type ChangeRoleBody = NonNullable<
  paths["/api/v1/projects/{project_id}/members/{user_id}"]["patch"]["requestBody"]
>["content"]["application/json"]

export function useAddMember(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (body: AddMemberBody): Promise<ProjectMemberResponse> =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/members", {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: (member) => {
      toast.success(`Added ${member.user.username}`)
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

export function useChangeMemberRole(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ userId, role }: { userId: string; role: ChangeRoleBody["role"] }) =>
      unwrap(
        await api.PATCH("/api/v1/projects/{project_id}/members/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
          body: { role },
        }),
      ),
    onSuccess: (_data, { role }) => {
      toast.success(`Role set to ${ROLE_LABEL[role]}`)
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

export function useRemoveMember(projectId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (userId: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/projects/{project_id}/members/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
        }),
      ),
    onSuccess: () => {
      toast.success("Member removed")
      invalidateMembership(qc, projectId)
    },
    onError: showApiError,
  })
}

async function lookupMemberResponse(projectId: string, q: string): Promise<MemberLookupResponse> {
  return unwrap(
    await api.GET("/api/v1/projects/{project_id}/members/lookup", {
      params: { path: { project_id: projectId }, query: { q } },
    }),
  )
}

const memberLookupQuery = (projectId: string | undefined, q: string) =>
  queryOptions({
    queryKey: projectKeys.memberLookup(projectId, q),
    queryFn: async (): Promise<MemberLookupResponse> => lookupMemberResponse(projectId!, q),
    enabled: !!projectId && q.length >= 2,
    staleTime: 30_000,
  })

/**
 * Users an owner's search box can offer to add. The substring-vs-exact behaviour
 * behind `q` is a settings-gated backend concern (`sharing.memberLookup`); this
 * hook just calls the endpoint the schema exposes either way and only fires past
 * two characters, so a single keystroke doesn't round-trip.
 */
export function useMemberLookup(projectId: string | undefined, q: string, opts?: ReadOptions) {
  const query = memberLookupQuery(projectId, q.trim())
  return useQuery({ ...query, ...gated(query, opts) })
}

/**
 * Plain async lookup for the exact-entry path: a caller typing a full username or
 * email and pressing enter, which must resolve even when `sharing.memberLookup` is
 * off and the substring search behind the hook above never fires.
 */
export async function lookupMember(projectId: string, q: string): Promise<UserPublicResponse[]> {
  return (await lookupMemberResponse(projectId, q)).data
}
