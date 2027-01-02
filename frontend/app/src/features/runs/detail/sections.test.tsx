/** Sections of the run page: the tab bar, section defaults, failure banner, and the state each switch keeps. */
import { cleanup, screen, waitFor, within } from "@testing-library/react"
import { useState } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { QueryBoundary } from "@/components/QueryBoundary"
import type { components } from "@/lib/api/schema"
import { RUN_JOBS, renderApp } from "@/test/query-harness"
import { TabProvider, useOpenDescriptors } from "@/workspace"
import { ExecutionSection, OutputsSection, OverviewSection } from "../sections"
import {
  RUN_ID,
  http,
  run,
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

/** The id of the run whose section body throws, per section. */
const broken = vi.hoisted(() => ({ overview: "", execution: "", outputs: "" }))
const throwFor = (section: keyof typeof broken, runId: string) => {
  if (broken[section] === runId) throw new Error(`${section} body broke`)
}

vi.mock("./OverviewTab", async (importOriginal) => {
  const { OverviewTab } = await importOriginal<typeof import("./OverviewTab")>()
  return {
    OverviewTab: (props: Parameters<typeof OverviewTab>[0]) => {
      throwFor("overview", props.run.id)
      return <OverviewTab {...props} />
    },
  }
})
vi.mock("./ExecutionTab", async (importOriginal) => {
  const { ExecutionTab } = await importOriginal<typeof import("./ExecutionTab")>()
  return {
    ExecutionTab: (props: Parameters<typeof ExecutionTab>[0]) => {
      throwFor("execution", props.run.id)
      return <ExecutionTab {...props} />
    },
  }
})
vi.mock("./OutputsTab", async (importOriginal) => {
  const { OutputsTab } = await importOriginal<typeof import("./OutputsTab")>()
  return {
    OutputsTab: (props: Parameters<typeof OutputsTab>[0]) => {
      throwFor("outputs", props.runId)
      return <OutputsTab {...props} />
    },
  }
})

installRunPageLifecycle()
beforeEach(() => {
  Object.assign(broken, { overview: "", execution: "", outputs: "" })
})

// What a guest script can put into a wildcard or a resource.
const HOSTILE = {
  object: { toString: 1 },
  nested: { a: { b: [1] } },
  long: "x".repeat(60_000),
}
const CUT = /x{200}…/

const HOSTILE_JOBS: components["schemas"]["RunJobsResponse"] = {
  jobs: [
    {
      snakemake_job_id: 1,
      rule: "solve",
      status: "FAILED",
      wildcards: HOSTILE,
      resources: HOSTILE,
      outputs: ["results/solved.csv"],
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:01Z",
    },
  ],
  rules: [],
  rulegraph: null,
  graph_truncated: false,
}

const OTHER_RUN_ID = "22222222-2222-2222-2222-222222222222"

const SECTIONS = {
  overview: OverviewSection,
  execution: ExecutionSection,
  outputs: OutputsSection,
}

/** One section inside the run's tab, with a button that hands it another run. */
function SectionHost({ section }: { section: keyof typeof SECTIONS }) {
  const [runId, setRunId] = useState(RUN_ID)
  const desc = useOpenDescriptors()[0]
  const Section = SECTIONS[section]
  return (
    <TabProvider groupId="g1" desc={desc!}>
      <button type="button" onClick={() => setRunId(OTHER_RUN_ID)}>
        Next run
      </button>
      <Section entity={run({ id: runId })} />
    </TabProvider>
  )
}

const BROKEN_NOTICE = "This view could not be displayed."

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
    setup({
      runOverrides: { status: "COMPLETED" },
      state: { section: "workflow" },
    })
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
    setup({
      runOverrides: { status: "COMPLETED" },
      state: { section: "execution" },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    await loaded()

    expect(await screen.findByRole("button", { name: /^per_sample.*\(job 1\)/ })).toHaveAttribute(
      "aria-pressed",
      "false",
    )
    expect(screen.queryByRole("button", { name: "Close log" })).not.toBeInTheDocument()
  })

  it.each([
    { section: "overview", shows: () => screen.findAllByText(CUT) },
    { section: "execution", shows: () => screen.findByText("Resources") },
    { section: "outputs", shows: () => screen.findByText("solved.csv") },
  ])("renders $section for a run with hostile wildcards and resources", async (row) => {
    setup({
      runOverrides: {
        status: "FAILED",
        failed_job: {
          snakemake_job_id: 1,
          rule: "solve",
          wildcards: HOSTILE,
        },
      },
      state: { section: row.section, job: "1" },
      scratch: { execution: { sheet: "summary", row: "" } },
    })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, HOSTILE_JOBS)
    http.route(`/api/v1/projects/p1/networks`, { data: [] })
    await loaded()

    expect(await row.shows()).toBeTruthy()
    expect(screen.queryByText(BROKEN_NOTICE)).not.toBeInTheDocument()
  })

  it.each([
    { section: "overview", other: "Execution" },
    { section: "execution", other: "Outputs" },
    { section: "outputs", other: "Overview" },
  ] as const)("keeps a throw in $section inside that section", async ({ section, other }) => {
    const { default: userEvent } = await import("@testing-library/user-event")
    // React reports every caught render error on the console.
    vi.spyOn(console, "error").mockImplementation(() => {})
    broken[section] = RUN_ID
    setup({ runOverrides: { status: "COMPLETED" }, state: { section } })
    http.route(`/api/v1/runs/${RUN_ID}/jobs`, RUN_JOBS)
    http.route(`/api/v1/projects/p1/networks`, { data: [] })
    await loaded()

    expect(await screen.findByText(BROKEN_NOTICE)).toBeInTheDocument()
    expect(screen.getAllByRole("tab").length).toBeGreaterThanOrEqual(6)

    await userEvent.click(screen.getByRole("tab", { name: other }))
    expect(screen.getByRole("tab", { name: other })).toHaveAttribute("aria-selected", "true")
    expect(screen.queryByText(BROKEN_NOTICE)).not.toBeInTheDocument()
  })

  it.each(["overview", "execution", "outputs"] as const)(
    "recovers a broken %s section when the run id changes",
    async (section) => {
      const { default: userEvent } = await import("@testing-library/user-event")
      vi.spyOn(console, "error").mockImplementation(() => {})
      broken[section] = RUN_ID
      setup()
      // Unmounts the page, since this test mounts one section on its own.
      cleanup()
      const noJobs = { jobs: [], rules: [], rulegraph: null, graph_truncated: false }
      http.route(`/api/v1/runs/${RUN_ID}/jobs`, noJobs)
      http.route(`/api/v1/runs/${OTHER_RUN_ID}/jobs`, noJobs)
      http.route(`/api/v1/projects/p1/networks`, { data: [] })
      const view = renderApp(<SectionHost section={section} />, { stub: http })
      const host = view.container

      expect(await within(host).findByText(BROKEN_NOTICE)).toBeInTheDocument()

      await userEvent.click(within(host).getByRole("button", { name: "Next run" }))
      await waitFor(() => expect(within(host).queryByText(BROKEN_NOTICE)).not.toBeInTheDocument())
    },
  )

  it.each(["execution", "outputs"] as const)(
    "leaves a failed read in %s to the pane, whose retry reads again",
    async (section) => {
      const { default: userEvent } = await import("@testing-library/user-event")
      vi.spyOn(console, "error").mockImplementation(() => {})
      setup()
      cleanup()
      http.route(`/api/v1/projects/p1/networks`, { data: [] })
      http.route(`/api/v1/runs/${RUN_ID}/jobs`, () => {
        throw new TypeError("Failed to fetch")
      })
      renderApp(
        <QueryBoundary
          notFound={<p>pane missing</p>}
          renderError={(_, retry) => (
            <button type="button" onClick={retry}>
              Pane retry
            </button>
          )}
        >
          <SectionHost section={section} />
        </QueryBoundary>,
        { stub: http },
      )
      const retry = await screen.findByRole("button", { name: "Pane retry" })

      http.route(`/api/v1/runs/${RUN_ID}/jobs`, { detail: "Run not found" }, 404)
      await userEvent.click(retry)
      expect(await screen.findByText("pane missing")).toBeInTheDocument()
    },
  )
})
