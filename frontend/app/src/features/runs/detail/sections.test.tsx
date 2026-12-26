/** Sections of the run page: the tab bar, section defaults, failure banner, and the state each switch keeps. */
import { screen, waitFor } from "@testing-library/react"
import { describe, expect, it, vi } from "vitest"
import { RUN_JOBS } from "@/test/query-harness"
import {
  RUN_ID,
  http,
  loaded,
  tabState,
  setup,
  installRunPageLifecycle,
} from "../RunPage.test.fixtures"

// @pierre/diffs highlights via Shiki and virtualizes, neither of which jsdom can
// run, so stand-ins echo the props the config tab wires up.
vi.mock("@pierre/diffs/react", () => ({
  File: ({ file }: { file: { name: string; contents: string } }) => (
    <div data-testid="config-file" data-name={file.name}>
      {file.contents}
    </div>
  ),
  FileDiff: ({ fileDiff }: { fileDiff: { name?: string; prevName?: string } }) => (
    <div data-testid="config-diff">
      <span data-testid="diff-old">{fileDiff.prevName}</span>
      <span data-testid="diff-new">{fileDiff.name}</span>
    </div>
  ),
}))

installRunPageLifecycle()

describe("RunPage sections", () => {
  it("renders the section tabs in order", async () => {
    setup()
    await loaded()
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent)
    expect(tabs).toEqual(["Overview", "Inputs", "Compare", "Execution", "Outputs", "Config"])
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("lands a finished run on Overview, which reads neither its outputs nor the networks", async () => {
    setup({ runOverrides: { status: "COMPLETED" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    await screen.findByText("pypsa-eur")
    expect(http.requests.filter((r) => /\/(outputs|networks)$/.test(r.path))).toEqual([])
  })

  it("honours a stored config section regardless of status", async () => {
    setup({ config: "run:\n  co2limit: 0", state: { section: "config" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /config/i })).toHaveAttribute("aria-selected", "true")
    expect(await screen.findByTestId("config-file")).toBeInTheDocument()
  })

  it("falls back to the default section for a stale section the retired Workflow tab left behind", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "workflow" } })
    await loaded()
    expect(screen.getByRole("tab", { name: /overview/i })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByRole("tab", { name: /workflow/i })).not.toBeInTheDocument()
  })

  it("writes the section into the tab's state on a section click", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup()
    http.route("/api/v1/projects/p1/boards/compare", {
      scope_kind: "compare",
      scope_id: RUN_ID,
      name: "run",
      version: "v1",
      figures: [],
      hidden: [],
      skipped: [],
      missing: [],
    })
    await loaded()
    for (const section of ["outputs", "compare"]) {
      const tab = screen.getByRole("tab", { name: new RegExp(section, "i") })
      await userEvent.click(tab)
      expect(tabState()).toMatchObject({ section })
      expect(tab).toHaveAttribute("aria-selected", "true")
    }
    const boards = () => http.requests.filter((r) => r.path.endsWith("/boards/compare"))
    await waitFor(() => expect(boards()).toHaveLength(1))
  })

  it("keeps a picked job and an open panel across a switch to Outputs and back", async () => {
    const { default: userEvent } = await import("@testing-library/user-event")
    setup() // a live run, defaulting to Execution
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    await userEvent.click(await screen.findByRole("button", { name: /^per_sample.*\(job 1\)/ }))
    expect(screen.getByRole("button", { name: "Close log" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("tab", { name: /outputs/i }))
    await userEvent.click(screen.getByRole("tab", { name: /execution/i }))

    expect(await screen.findByRole("button", { name: "Close log" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
  })

  it("opens a field-free link to execution without a selection", async () => {
    setup({ runOverrides: { status: "COMPLETED" }, state: { section: "execution" } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    )
    expect(screen.queryByRole("button", { name: "Close log" })).not.toBeInTheDocument()
  })
})
