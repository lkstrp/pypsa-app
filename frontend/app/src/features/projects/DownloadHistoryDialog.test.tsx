/** The history download: the command it teaches, the link it offers, and a project with nothing to give. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, expect, it, vi } from "vitest"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { DownloadHistoryDialog } from "./DownloadHistoryDialog"

const PROJECT_ID = "22222222-2222-2222-2222-222222222222"
const COMMAND =
  "git fetch pypsa-app-nordics-2040.bundle pypsa-app/nordics-2040:pypsa-app/nordics-2040"

const ready = {
  status: "ready",
  error: null as string | null,
  workflow_url: "https://example.org/model",
  workflow_sha: "a".repeat(40),
  branch: "pypsa-app/nordics-2040-2",
  history_branch: "pypsa-app/nordics-2040" as string | null,
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const open = (workflow: object, status = 200) => {
  http.route(`/api/v1/projects/${PROJECT_ID}/workflow`, workflow, status)
  renderApp(
    <DownloadHistoryDialog
      request={{ kind: "download-history", projectId: PROJECT_ID }}
      onOpenChange={vi.fn()}
    />,
    { stub: http },
  )
}

const link = () => document.querySelector("a[download]")

it("shows the fetch command and links the bundle", async () => {
  open(ready)
  expect(await screen.findByText(COMMAND)).toBeInTheDocument()
  expect(link()).toHaveAttribute("href", `/api/v1/projects/${PROJECT_ID}/history/bundle`)
  expect(link()).toHaveTextContent("Download history")
})

it("copies the command", async () => {
  const user = userEvent.setup()
  const writeText = vi.fn().mockResolvedValue(undefined)
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true })
  open(ready)
  await user.click(await screen.findByRole("button", { name: "Copy command" }))
  await waitFor(() => expect(writeText).toHaveBeenCalledWith(COMMAND))
  expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
})

it.each([
  { status: "unfilled", error: null },
  { status: "failed", error: "The template could not be downloaded" },
])("offers no download without a history, status $status", async ({ status, error }) => {
  open({ ...ready, status, error, branch: null, history_branch: null })
  expect(await screen.findByText("This project has no history yet.")).toBeInTheDocument()
  if (error) expect(screen.getByText(error)).toBeInTheDocument()
  expect(screen.queryByText(/git fetch/)).toBeNull()
  expect(link()).toBeNull()
})

it.each(["ready", "absent"])("says why the history is unavailable, status %s", async (status) => {
  const error = "The project's workflow source is recorded but not on disk."
  open({ ...ready, status, error, branch: null, history_branch: null })
  expect(await screen.findByText(error)).toBeInTheDocument()
  expect(screen.queryByText("This project has no history yet.")).toBeNull()
  expect(link()).toBeNull()
})
