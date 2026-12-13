import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { RUN, RUN_JOBS, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import type { RunJob } from "@/lib/api/types"
import { JobSheet } from "./JobSheet"
import type { TaggedLine } from "./timeline-model"

// The Sheet asks the viewport for its animations, which jsdom lacks.
Element.prototype.getAnimations ??= () => []

const job = RUN_JOBS.jobs[0]!
const failed = RUN_JOBS.jobs[2]!

const LINES: TaggedLine[] = [
  { n: 1, text: "other job line", job: 99, error: false },
  { n: 2, text: "own line", job: job.snakemake_job_id, error: false },
  { n: 3, text: "unscoped", job: null, error: false },
]

const sheet = (over: Partial<Parameters<typeof JobSheet>[0]> = {}) => (
  <JobSheet
    run={RUN}
    job={job}
    jobs={RUN_JOBS.jobs}
    open
    tab="summary"
    onTab={() => {}}
    onClose={() => {}}
    lines={LINES}
    now={Date.parse("2026-01-01T01:00:00Z")}
    live={false}
    {...over}
  />
)
let http: FetchStub
let clicks: { href: string; target: string }[]
beforeEach(() => {
  http = stubFetch()
  clicks = []
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicks.push({ href: this.href, target: this.target })
  })
})
afterEach(() => vi.restoreAllMocks())

const LINKS = `/api/v1/projects/${RUN.project_id}/files/links`
const LINK = {
  url: "https://f.test/t/b.log",
  expires_at: "2030-01-01T00:00:00Z",
  source: "current",
  digest: null,
  size: 1,
}
const mount = (over: Partial<Parameters<typeof JobSheet>[0]> = {}) =>
  renderApp(sheet(over), { stub: http })

describe("JobSheet", () => {
  it("renders nothing before any job has ever been shown", () => {
    const { container } = render(sheet({ job: null, open: false }))
    expect(container).toBeEmptyDOMElement()
  })

  it("titles the sheet with rule, status, wall and the job id", () => {
    mount()
    expect(screen.getByRole("heading", { name: job.rule })).toBeInTheDocument()
    expect(screen.getByText(`#${job.snakemake_job_id}`)).toBeInTheDocument()
  })

  it("keeps the last-known job mounted through a close so the exit animation can play", () => {
    const { rerender } = render(sheet())
    rerender(sheet({ job: null, open: false }))
    expect(screen.getByRole("heading", { name: job.rule })).toBeInTheDocument()
  })

  it("shows the cache outcome and reason for a cache-hit job", () => {
    mount()
    expect(screen.getByText("Cache").nextElementSibling).toHaveTextContent("hit")
    expect(screen.getByText(job.reason!)).toBeInTheDocument()
  })

  it("shows a dash, not 'not cacheable', for a failed job with no cache outcome", () => {
    mount({ job: failed })
    expect(screen.getByText("Cache").nextElementSibling).toHaveTextContent("–")
    expect(screen.queryByText("not cacheable")).not.toBeInTheDocument()
  })

  it("has no Status row (the title carries it) and says 'No benchmark' without a dash", () => {
    mount({ job: { ...job, max_rss_mb: null } })
    expect(screen.queryByText("Status")).not.toBeInTheDocument()
    expect(screen.getByText("Peak memory").nextElementSibling).toHaveTextContent(/^No benchmark$/)
  })

  it("shows 'not cacheable' for a completed job with no cache outcome", () => {
    mount({ job: { ...job, cache: null, reason: null } })
    expect(screen.getByText("not cacheable")).toBeInTheDocument()
  })

  it("shows cause, scheduler job, resources and the log and benchmark paths", () => {
    const rich: RunJob = {
      ...failed,
      cause: "oom-killed",
      cause_class: "resource-kill",
      scheduler_job_id: "12345_7",
      resources: { mem_mb: 4000 },
      log_path: "logs/s.log",
      benchmark_path: "benchmarks/s.tsv",
      cpu_seconds: 42,
    }
    mount({ job: rich })
    expect(screen.getByText("Cause").nextElementSibling).toHaveTextContent("Resource kill")
    expect(screen.getByText("Cause").nextElementSibling).toHaveTextContent("oom-killed")
    expect(screen.getByText("Scheduler job").nextElementSibling).toHaveTextContent("12345_7")
    expect(screen.getByText("Resources").nextElementSibling).toHaveTextContent("mem_mb")
    expect(screen.getByText("Log file").nextElementSibling).toHaveTextContent("logs/s.log")
    expect(screen.getByText("Benchmark").nextElementSibling).toHaveTextContent("benchmarks/s.tsv")
    expect(screen.getByText("CPU time").nextElementSibling).toHaveTextContent("42")
  })

  it("hides the cause and scheduler rows without them and folds the traceback", async () => {
    mount({
      job: {
        ...failed,
        cause_class: null,
        scheduler_job_id: null,
        traceback: "TB_first\nTB_second",
      },
    })
    expect(screen.queryByText("Scheduler job")).not.toBeInTheDocument()
    expect(screen.queryByText(/TB_first/)).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: /Show traceback/ }))
    expect(screen.getByText(/TB_first/)).toBeInTheDocument()
  })

  it("switches tabs through onTab", async () => {
    const onTab = vi.fn()
    mount({ onTab })
    await userEvent.click(screen.getByRole("tab", { name: "Command" }))
    expect(onTab).toHaveBeenCalledWith("command")
  })

  it("shows only the job's own lines on the Log tab, with the log-file link", () => {
    mount({ tab: "log", job: { ...job, log_path: "logs/b.log" } })
    expect(screen.getByText("own line")).toBeInTheDocument()
    expect(screen.queryByText("other job line")).toBeNull()
    expect(screen.queryByText("unscoped")).toBeNull()
    expect(screen.getByRole("link", { name: /open job log/i })).toHaveAttribute(
      "href",
      expect.stringContaining("logs/b.log"),
    )
    expect(screen.getByRole("button", { name: /copy/i })).toBeInTheDocument()
  })

  it("shows the shell command on the Command tab", () => {
    mount({
      tab: "command",
      job: { ...job, shellcmd: "python solve.py --x 1" },
    })
    expect(screen.getByText("python solve.py --x 1")).toBeInTheDocument()
  })

  describe("the job log link", () => {
    const logJob = { ...job, log_path: "logs/b.log" }
    const openLog = async () => {
      mount({ tab: "log", job: logJob })
      await userEvent.click(screen.getByRole("link", { name: /open job log/i }))
    }

    it("mints the run's version as text and opens the minted url in a new tab", async () => {
      http.route(LINKS, { items: [LINK] }, 200)
      await openLog()
      await vi.waitFor(() => expect(clicks).toEqual([{ href: LINK.url, target: "_blank" }]))
      expect(http.last()?.body).toEqual({
        items: [{ path: "logs/b.log", at: `run:${RUN.id}`, as: "text" }],
      })
    })

    it("shows a mint error in the sheet with the download texts", async () => {
      http.route(
        LINKS,
        {
          items: [
            {
              path: "logs/b.log",
              status: 500,
              code: "blob_corrupt",
              detail: "digest",
            },
          ],
        },
        200,
      )
      await openLog()
      expect(await screen.findByRole("alert")).toHaveTextContent(/integrity check/i)
      expect(clicks).toEqual([])
    })

    it("offers the current file when the run's version is gone, keeping the text form", async () => {
      http.route(
        LINKS,
        {
          items: [
            {
              path: "logs/b.log",
              status: 404,
              code: "run_version_gone",
              detail: "gone",
              run_id: RUN.id,
            },
          ],
        },
        200,
      )
      await openLog()
      http.route(LINKS, { items: [LINK] }, 200)
      await userEvent.click(await screen.findByRole("button", { name: /open current file/i }))
      await vi.waitFor(() => expect(clicks).toEqual([{ href: LINK.url, target: "_blank" }]))
      expect(http.last()?.body).toEqual({
        items: [{ path: "logs/b.log", at: "", as: "text" }],
      })
    })
  })
})
