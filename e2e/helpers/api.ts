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

/** Upload the fixture under a unique stem and wait for its ready record, so re-runs on a shared stack stay apart. */
export async function importFixtureNetwork(
  request: APIRequestContext,
  projectId: string,
  stem: string,
): Promise<NetworkEntry> {
  const upload = await request.post(`/api/v1/projects/${projectId}/networks/upload`, {
    multipart: {
      file: {
        name: `${stem}.nc`,
        mimeType: "application/x-netcdf",
        buffer: readFileSync(FIXTURE),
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

/**
 * The project's config `name`, created with `values` set on first use. A run starts
 * from a config object, not a file; the clone already imports the checkout's
 * `config/config.yaml` as `config`.
 */
export async function ensureConfig(
  request: APIRequestContext,
  projectId: string,
  name: string,
  values: Record<string, unknown>,
): Promise<string> {
  const json = { Accept: "application/json", "Content-Type": "application/json" }
  const base = `/api/v1/projects/${projectId}/configs`
  const listed = await request.get(base, { headers: json })
  expect(listed.ok(), await listed.text()).toBeTruthy()
  const configs = (await listed.json()).data as { name: string }[]
  if (configs.some((c) => c.name === name)) return name
  const created = await request.post(base, { headers: json, data: { name } })
  expect(created.status(), await created.text()).toBe(201)
  const changes = Object.entries(values).map(([key, value]) => ({
    path: key,
    op: "set",
    value,
  }))
  const written = await request.patch(`${base}/${(await created.json()).id}/draft`, {
    headers: json,
    data: { changes },
  })
  expect(written.ok(), await written.text()).toBeTruthy()
  return name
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

/** Mint one file-host URL for a current-state project file through the batch endpoint. */
export async function mintFileLink(
  request: APIRequestContext,
  projectId: string,
  filePath: string,
  as: "inline" | "download" | "text" | "zip",
): Promise<string> {
  const response = await request.post(`/api/v1/projects/${projectId}/files/links`, {
    data: { items: [{ path: filePath, at: "", as }] },
  })
  expect(response.status(), await response.text()).toBe(200)
  const { items } = (await response.json()) as { items: { url?: string; code?: string }[] }
  const url = items[0]?.url
  if (!url) throw new Error(`mint of ${filePath} failed: ${JSON.stringify(items[0])}`)
  return url
}
