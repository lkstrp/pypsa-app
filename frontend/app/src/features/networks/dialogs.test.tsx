/**
 * The upload dialog's job is to hand a source to the import mutation and then
 * get out of the way. An import runs for minutes, so a dialog that waits for it
 * holds the whole UI hostage — the closing is the behaviour under test here.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useLocation } from "react-router"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { components } from "@/lib/api/schema"
import {
  NETWORK_ENTRY,
  PROJECT,
  VERSION,
  apiRequests,
  renderApp,
  routeProject,
  stubFetch,
  toasts,
  type FetchStub,
  type RenderAppOptions,
} from "@/test/query-harness"
import { UploadNetworkDialog } from "./dialogs"

let http: FetchStub

const PROJECT_ID = "p1"

beforeEach(() => {
  http = stubFetch()
  routeProject(http, { ...PROJECT, id: PROJECT_ID })
  // An import answers with the stored entry, and the project the upload lands in is re-read after it.
  http.route(`/api/v1/projects/${PROJECT_ID}/networks/upload`, NETWORK_ENTRY, 202)
  http.route(`/api/v1/projects/${PROJECT_ID}/networks/upload-url`, NETWORK_ENTRY, 202)
})

const setup = (auth?: RenderAppOptions["auth"]) => {
  const onOpenChange = vi.fn()
  renderApp(
    <UploadNetworkDialog
      request={{ kind: "upload-network", projectId: PROJECT_ID }}
      onOpenChange={onOpenChange}
    />,
    { stub: http, auth },
  )
  return { onOpenChange }
}

const importButton = () => screen.getByRole("button", { name: "Import network" })
const fileInput = () => document.querySelector<HTMLInputElement>('input[type="file"]')!

const errors = () =>
  toasts()
    .filter((t) => t.kind === "error")
    .map((t) => t.message)

const REFUSED = [
  [
    "grid.h5",
    'HDF5 networks are not read, only .nc networks are accepted. Convert it with: pypsa.Network("grid.h5").export_to_netcdf("grid.nc")',
  ],
  [
    "grid.xlsx",
    'Excel networks are not read, only .nc networks are accepted. Convert it with: pypsa.Network("grid.xlsx").export_to_netcdf("grid.nc")',
  ],
]

function LocationProbe() {
  const { pathname } = useLocation()
  return <div data-testid="location">{pathname}</div>
}

/** A schema-complete project response, the stem-named project a no-`projectId`
 *  import creates for itself before importing into it. Routed with an explicit
 *  status regardless, since the harness's own schema check on this path would
 *  check the GET (list) shape rather than this create response, `satisfies`
 *  here is what keeps this fixture itself honest instead. */
const stemProject = (name: string) =>
  ({
    id: "p9",
    name,
    effective_role: "owner" as const,
    instance_visible: false,
    via_admin: false,
    path_missing: false,
    name_is_default: false,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
  }) satisfies components["schemas"]["ProjectResponse"]

describe("UploadNetworkDialog", () => {
  it("closes as soon as a URL import starts, rather than waiting it out", async () => {
    const { onOpenChange } = setup()
    const url = "https://example.org/grid.nc"
    await userEvent.type(screen.getByLabelText(/url to network file/i), url)
    await userEvent.click(importButton())

    // No waitFor, since the close must not depend on the import finishing.
    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "POST" && r.path === "/api/v1/projects/p1/networks/upload-url",
        ),
      ).toBe(true),
    )
    const post = apiRequests(http).find(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/p1/networks/upload-url",
    )
    expect(post?.body).toEqual({ url })
  })

  it("sends a .nc file upload and closes at once", async () => {
    const { onOpenChange } = setup()
    const file = new File(["netcdf"], "grid.nc", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    // Method and path only, since the fetch stub cannot read a FormData body.
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "POST" && r.path === "/api/v1/projects/p1/networks/upload",
        ),
      ).toBe(true),
    )
    await waitFor(() => expect(toasts().map((t) => t.message)).toContain("Import started"))
  })

  it("also accepts an upper-case .NC upload", async () => {
    const { onOpenChange } = setup()
    const file = new File(["netcdf"], "BASE.NC", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    expect(toasts()).toEqual([])
    await userEvent.click(importButton())

    expect(onOpenChange).toHaveBeenCalledWith(false)
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "POST" && r.path === "/api/v1/projects/p1/networks/upload",
        ),
      ).toBe(true),
    )
  })

  it.each(REFUSED)("refuses a picked %s with the conversion line", async (name, refusal) => {
    setup()
    const file = new File(["data"], name, { type: "application/octet-stream" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(errors()).toEqual([refusal]))
    expect(importButton()).toBeDisabled()
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
  })

  it.each(REFUSED)("refuses a URL to %s and sends nothing", async (name, refusal) => {
    const { onOpenChange } = setup()
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      `https://example.org/data/${name}?token=a.nc`,
    )
    await userEvent.click(importButton())

    expect(errors()).toEqual([refusal])
    expect(onOpenChange).not.toHaveBeenCalled()
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
  })

  it.each(REFUSED)("refuses %s when the dialog was opened with it", async (name, refusal) => {
    const onOpenChange = vi.fn()
    renderApp(
      <UploadNetworkDialog
        request={{ kind: "upload-network", file: new File(["data"], name) }}
        onOpenChange={onOpenChange}
      />,
      { stub: http },
    )
    await userEvent.click(importButton())

    expect(errors()).toEqual([refusal])
    expect(onOpenChange).not.toHaveBeenCalled()
    // A refused file must not leave a new project behind.
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
  })

  it("rejects an unsupported file with a toast and never uploads it", async () => {
    const { onOpenChange } = setup()
    const file = new File(["plain"], "notes.txt", { type: "text/plain" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(errors()).toEqual(["File type not accepted"]))
    expect(importButton()).toBeDisabled()
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
    expect(onOpenChange).not.toHaveBeenCalled()
  })

  it("offers no local file tab on a server, where the filesystem is a container's", () => {
    setup()
    expect(screen.queryByRole("tab", { name: /local file/i })).not.toBeInTheDocument()
  })

  it("keeps Upload disabled until a source is chosen", async () => {
    setup()
    expect(importButton()).toBeDisabled()
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      "https://example.org/grid.nc",
    )
    expect(importButton()).toBeEnabled()
  })

  it("closes via Cancel without importing anything", async () => {
    const { onOpenChange } = setup()
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }))

    expect(onOpenChange).toHaveBeenCalledWith(false, expect.anything())
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
  })
})

/**
 * With no `projectId` prop (e.g. reached from the palette with no active
 * project), Upload stays enabled. The dialog creates a project of its own,
 * named after whatever names the source, and imports into that instead.
 */
describe("UploadNetworkDialog with no project", () => {
  const setupNoProject = () => {
    http.route("/api/v1/projects/p9/networks/upload", NETWORK_ENTRY, 202)
    http.route("/api/v1/projects/p9/networks/upload-url", NETWORK_ENTRY, 202)
    const onOpenChange = vi.fn()
    renderApp(
      <>
        <UploadNetworkDialog request={{ kind: "upload-network" }} onOpenChange={onOpenChange} />
        <LocationProbe />
      </>,
      { stub: http },
    )
    return { onOpenChange }
  }

  it("names the project after a picked file's stem, imports into it and navigates there", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("grid"), 201)
    const file = new File(["netcdf"], "grid.nc", { type: "application/x-netcdf" })
    fireEvent.change(fileInput(), { target: { files: [file] } })

    await waitFor(() => expect(importButton()).toBeEnabled())
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === "/api/v1/projects/",
      )
      expect(post?.body).toEqual({ name: "grid" })
    })
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/projects/p9"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "POST" && r.path === "/api/v1/projects/p9/networks/upload",
        ),
      ).toBe(true),
    )
    // The project is created, and only then imported into, never the other
    // way around, which would have nothing to import into yet.
    const projectIdx = apiRequests(http).findIndex(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/",
    )
    const importIdx = apiRequests(http).findIndex(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/p9/networks/upload",
    )
    expect(importIdx).toBeGreaterThan(projectIdx)
  })

  it.each(REFUSED)("creates no project for a URL to %s", async (name, refusal) => {
    setupNoProject()
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      `https://example.org/${name}`,
    )
    await userEvent.click(importButton())

    expect(errors()).toEqual([refusal])
    expect(apiRequests(http).some((r) => r.method === "POST")).toBe(false)
  })

  it("creates no project for a refused URL with a stray % in its name", async () => {
    setupNoProject()
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      "https://example.org/load_100%.h5",
    )
    await userEvent.click(importButton())

    expect(errors()).toEqual([
      'HDF5 networks are not read, only .nc networks are accepted. Convert it with: pypsa.Network("load_100%.h5").export_to_netcdf("load_100%.nc")',
    ])
    expect(apiRequests(http)).toEqual([])
  })

  it("names the project after a URL's decoded last segment stem, dropping the extension", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("My Grid"), 201)
    await userEvent.type(
      screen.getByLabelText(/url to network file/i),
      "https://example.org/data/My%20Grid.nc",
    )
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === "/api/v1/projects/",
      )
      expect(post?.body).toEqual({ name: "My Grid" })
    })
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/projects/p9"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "POST" && r.path === "/api/v1/projects/p9/networks/upload-url",
        ),
      ).toBe(true),
    )
    // Filed under the project the dialog just created for it, and only after
    // that project existed to be filed under.
    const projectIdx = apiRequests(http).findIndex(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/",
    )
    const importIdx = apiRequests(http).findIndex(
      (r) => r.method === "POST" && r.path === "/api/v1/projects/p9/networks/upload-url",
    )
    expect(importIdx).toBeGreaterThan(projectIdx)
    expect(apiRequests(http)[importIdx]?.body).toEqual({
      url: "https://example.org/data/My%20Grid.nc",
    })
  })

  it("leaves the project unnamed when a URL reduces to nothing but slashes", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("Untitled project 1"), 201)
    const input = screen.getByLabelText(/url to network file/i)
    await userEvent.type(input, "///")
    // The field's own `type="url"` validation would block a click-triggered
    // submit of this malformed value, so the form is submitted directly instead.
    fireEvent.submit(input.closest("form")!)

    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === "/api/v1/projects/",
      )
      expect(post?.body).toEqual({})
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("leaves the project unnamed for a host-only URL, never naming it after the host", async () => {
    const { onOpenChange } = setupNoProject()
    http.route("/api/v1/projects/", stemProject("Untitled project 1"), 201)
    await userEvent.type(screen.getByLabelText(/url to network file/i), "https://example.org")
    await userEvent.click(importButton())

    await waitFor(() => {
      const post = apiRequests(http).find(
        (r) => r.method === "POST" && r.path === "/api/v1/projects/",
      )
      expect(post?.body).toEqual({})
    })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })
})

/** With local files the dialog uploads as before and adds Open from disk. */
describe("UploadNetworkDialog with local files and no auth", () => {
  const setupLocal = () => {
    return setup({
      version: {
        local_files: true,
        auth: { ...VERSION.auth, enabled: false },
        runs_enabled: true,
      },
    })
  }

  it("points to Open from disk and says nothing about sharing, which needs auth", async () => {
    setupLocal()
    await screen.findByText(/to work on a file in place use open/i)
    expect(screen.queryByText(/share/i)).not.toBeInTheDocument()
  })
})
