/** The few HTTP calls a journey makes outside the browser: account, network seed and workflow clone. */
import { readFileSync } from "node:fs"
import path from "node:path"

import { expect, type APIRequestContext } from "@playwright/test"

/** The stack's shared test admin, the same `stack_user.json` the integration suite reads. */
export const E2E_USER: { username: string; email: string; password: string } = JSON.parse(
  readFileSync(path.join(__dirname, "..", "..", "tests", "fixtures", "stack_user.json"), "utf8"),
)

/**
 * Make sure the stack has its admin, whoever got there first.
 *
 * A cold stack answers 201. A warm one (a re-run, or one the integration suite
 * already touched) answers 409, which is the expected path rather than an
 * error. Must run before a browser opens `/login`, because the login page
 * bounces to `/setup` while no admin exists.
 */
export async function ensureUser(request: APIRequestContext): Promise<void> {
  const response = await request.post("/api/v1/auth/setup", { data: E2E_USER })
  const status = response.status()
  if (status === 201 || status === 409) return
  throw new Error(
    `POST /api/v1/auth/setup answered ${status}: ${(await response.text()).slice(0, 500)}`,
  )
}

const FIXTURE = path.join(__dirname, "..", "fixtures", "network.nc")

const IMPORT_TIMEOUT_MS = 120_000
const POLL_INTERVAL_MS = 1_000

export interface NetworkEntry {
  path: string
  state: string
  name: string
  error?: string | null
}

/** Upload a fixture (the default network by default) under a unique stem and wait for its ready record. */
export async function importFixtureNetwork(
  request: APIRequestContext,
  projectId: string,
  stem: string,
  fixture: string = FIXTURE,
): Promise<NetworkEntry> {
  const upload = await request.post(`/api/v1/projects/${projectId}/networks/upload`, {
    multipart: {
      file: {
        name: `${stem}.nc`,
        mimeType: "application/x-netcdf",
        buffer: readFileSync(fixture),
      },
    },
  })
  expect(upload.status(), await upload.text()).toBe(202)
  const recordPath = `networks/${stem}.record`
  const uploadPath = `networks/${stem}.nc`
  let entry: NetworkEntry | undefined
  await expect
    .poll(
      async () => {
        const response = await request.get(`/api/v1/projects/${projectId}/networks`)
        expect(response.status(), await response.text()).toBe(200)
        const { data } = (await response.json()) as { data: NetworkEntry[] }
        entry = data.find((e) => e.path === recordPath)
        // A failed conversion stays listed at the upload path, so fail fast instead of polling to timeout.
        const failed = data.find((e) => e.path === uploadPath && e.state === "failed")
        if (failed) {
          throw new Error(`network conversion failed: ${failed.error ?? "no reason given"}`)
        }
        return entry?.state
      },
      { timeout: IMPORT_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("ready")
  return entry as NetworkEntry
}

/** An empty body would clone the default model from GitHub. */
const WORKFLOW_URL = "http://gitserver/workflow.git"

const WORKFLOW_TIMEOUT_MS = 2 * 60_000

/** Clone the fixture workflow at `main` and wait for its checkout. The Accept header keeps the SPA catch-all from answering with HTML. */
export async function cloneFixtureWorkflow(
  request: APIRequestContext,
  projectId: string,
): Promise<void> {
  const clone = await request.post(`/api/v1/projects/${projectId}/workflow`, {
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    data: { workflow: WORKFLOW_URL, ref: "main" },
  })
  expect(clone.ok(), await clone.text()).toBeTruthy()
  await expect
    .poll(
      async () => {
        const res = await request.get(`/api/v1/projects/${projectId}/workflow`)
        return res.ok() ? ((await res.json()).status as string) : "error"
      },
      { timeout: WORKFLOW_TIMEOUT_MS, intervals: [POLL_INTERVAL_MS] },
    )
    .toBe("ready")
}

/** Upload a file into the project workdir through the (unchanged) upload route. Needs a workflow checkout. */
export async function uploadWorkdirFile(
  request: APIRequestContext,
  projectId: string,
  workdirPath: string,
  content: Buffer,
  mimeType = "application/octet-stream",
): Promise<void> {
  const response = await request.post(`/api/v1/projects/${projectId}/workdir/files`, {
    multipart: {
      path: workdirPath,
      file: { name: path.basename(workdirPath), mimeType, buffer: content },
    },
  })
  expect(response.status(), await response.text()).toBe(201)
}

/** Resolve a current-state project file through the app redirect and return the file-host URL. */
export async function followFileRedirect(
  request: APIRequestContext,
  projectId: string,
  filePath: string,
  as: "inline" | "download" | "text" | "zip",
): Promise<string> {
  const encoded = filePath.split("/").map(encodeURIComponent).join("/")
  const response = await request.get(`/api/v1/projects/${projectId}/files/${encoded}?as=${as}`, {
    maxRedirects: 0,
  })
  expect(response.status(), await response.text()).toBe(307)
  const location = response.headers()["location"]
  if (!location) throw new Error(`redirect of ${filePath} has no location header`)
  return location
}

const JSON_HEADERS = { Accept: "application/json", "Content-Type": "application/json" }

/**
 * Submit a run of the fixture workflow on the app's `local` backend and return its id.
 * The project needs its workflow first (`cloneFixtureWorkflow`).
 */
export async function submitFixtureRun(
  request: APIRequestContext,
  projectId: string,
  configfile = "config/config.yaml",
): Promise<string> {
  // The app registers its own `local` backend whatever compose/backends.yaml declares.
  const backendsRes = await request.get("/api/v1/runs/backends")
  expect(backendsRes.ok(), await backendsRes.text()).toBeTruthy()
  const backends = (await backendsRes.json()) as { id: string; name: string }[]
  const localBackend = backends.find((b) => b.name === "local")
  expect(
    localBackend,
    `no 'local' backend among ${backends.map((b) => b.name).join(", ")}`,
  ).toBeTruthy()

  const runRes = await request.post("/api/v1/runs/", {
    headers: JSON_HEADERS,
    data: { project_id: projectId, configfile, backend_id: localBackend!.id },
  })
  expect(runRes.ok(), await runRes.text()).toBeTruthy()
  const runId = (await runRes.json()).id as string
  expect(runId).toBeTruthy()
  return runId
}

const TERMINAL_RUN_STATUSES = ["COMPLETED", "FAILED", "CANCELLED", "CRASHED"]

/**
 * Poll a run until it reaches a terminal status and return that status. The default budget
 * covers the conda solve of a cold stack, since the fixture workflow ships no pixi.lock.
 */
export async function waitForRunSettled(
  request: APIRequestContext,
  runId: string,
  timeoutMs = 10 * 60_000,
): Promise<string> {
  let status = ""
  let httpError = ""
  await expect
    .poll(
      async () => {
        const res = await request.get(`/api/v1/runs/${runId}`, {
          headers: { Accept: "application/json" },
        })
        if (!res.ok()) {
          // Stop polling at once, the assertion below reports the response.
          httpError = `GET /api/v1/runs/${runId} returned ${res.status()}: ${await res.text()}`
          return true
        }
        status = (await res.json()).status as string
        return TERMINAL_RUN_STATUSES.includes(status)
      },
      { timeout: timeoutMs, intervals: [2_000] },
    )
    .toBe(true)
  expect(httpError, httpError).toBe("")
  return status
}

/** Create a report or map document through the project's document route and return its id. */
export async function createDocument(
  request: APIRequestContext,
  projectId: string,
  kind: "report" | "map",
  name: string,
  body?: Record<string, unknown>,
): Promise<string> {
  const response = await request.post(`/api/v1/projects/${projectId}/documents`, {
    data: { kind, name, ...(body ? { body } : {}) },
  })
  expect(response.status(), await response.text()).toBe(201)
  return ((await response.json()) as { id: string }).id
}

/** The route that reads and saves one document. */
export const documentPath = (projectId: string, documentId: string): string =>
  `/api/v1/projects/${projectId}/documents/${documentId}`
