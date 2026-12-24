/** Watch rows, the waiting step and the line above the composer. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it, vi } from "vitest"
import type { ChangeCardPart, MessagePart, ToolCallPart } from "@/lib/api/types"
import { PROJECT, RUN } from "@/test/query-harness"
import { useLayoutStore } from "@/workspace"
import {
  assistantMessage,
  http,
  installChatPaneLifecycle,
  runMonitor,
  settled,
  setup,
  source,
  userMessage,
  type Monitor,
  type SetupOptions,
  type TestMessage,
} from "./chat-pane.test.fixtures"

installChatPaneLifecycle()

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

const call = (id: string, name: string, over: Partial<ToolCallPart> = {}): ToolCallPart => ({
  type: "tool-call",
  id,
  name,
  args: {},
  summary: "ok",
  ...over,
})

/** A `run_config` call whose result names the run it started. */
const started = (id: string, runId: string) =>
  call(id, "run_config", { summary: JSON.stringify({ run_id: runId, status: "QUEUED" }) })

const changeCard = (...runIds: string[]): ChangeCardPart => ({
  type: "change-card",
  files: [],
  restorable: false,
  tabs: [],
  documents: [],
  study_steps: [],
  live: false,
  undoable: false,
  runs: runIds.map((run_id) => ({ run_id, name: "cfg.yaml" })),
})

const reply = (id: string, parts: MessagePart[], over: Partial<TestMessage> = {}) =>
  assistantMessage({ id, parts: { version: 1, parts }, ...over })

/** A settled reply that started `run-1`. */
const runReply = (over: Partial<TestMessage> = {}) =>
  reply("a1", [started("t1", "run-1"), changeCard("run-1")], over)

const secondMonitor = () => runMonitor({ id: "mon-2", subject_id: "run-2", name: "second.yaml" })

/** A watch whose run no longer exists. */
const goneMonitor = (over: Partial<Monitor> = {}): Monitor => {
  http.route("/api/v1/runs/run-1", { detail: "Run not found" }, 404)
  return runMonitor({ run_status: null, ...over })
}

const run = (over: Partial<typeof RUN> = {}) => ({
  ...RUN,
  id: "run-1",
  status: "RUNNING" as const,
  jobs_finished: 14,
  total_job_count: 38,
  ...over,
})

async function mount(options: SetupOptions) {
  // The turn card reads the project for its Undo button.
  http.route("/api/v1/projects/p1", PROJECT, 200)
  const mounted = setup({ runs: [run()], ...options })
  await screen.findByPlaceholderText(/ask/i)
  await settled()
  return mounted
}

const frame = (monitors: Monitor[]) => act(() => source().emit({ event: "monitors", monitors }))

const line = () => document.querySelector<HTMLElement>('[data-slot="running-line"]')
const row = (id: string) => document.querySelector<HTMLElement>(`[data-row-id="${id}"]`)
const timeline = () => screen.getByRole("button", { name: /^Work(ed|ing)/ })

describe("running line", () => {
  it("shows a live run, follows monitors frames and goes when the run settles", async () => {
    await mount({
      messages: [userMessage("Run it"), runReply()],
      view: { monitors: [runMonitor()] },
    })

    await waitFor(() => expect(line()).toHaveTextContent("14 of 38 jobs"))
    expect(line()).toHaveTextContent("cfg.yaml")
    expect(line()).toHaveTextContent("Running")
    expect(line()).not.toHaveTextContent("more")
    const composer = screen.getByPlaceholderText(/ask/i)
    expect(line()!.compareDocumentPosition(composer)).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
    expect(document.querySelector('[data-slot="ai-conversation"]')).not.toContainElement(line())

    frame([runMonitor({ state: "fired", settled_at: "2026-08-17T09:00:05Z" })])
    await waitFor(() => expect(line()).toBeNull())
  })

  it("turns its clock over together with the watch row's", async () => {
    vi.useFakeTimers({
      // jsdom drives its frames from setInterval, so they are faked with it.
      toFake: ["setInterval", "clearInterval", "requestAnimationFrame", "Date"],
      now: new Date("2026-08-17T09:01:00Z"),
    })
    await mount({ messages: [runReply()], view: { monitors: [runMonitor()] } })
    await waitFor(() => expect(line()).toHaveTextContent("14 of 38 jobs"))
    const clock = (el: HTMLElement | null) => el?.textContent?.match(/\d+:\d\d/)?.[0]

    // The row mounts between two ticks of the line.
    act(() => vi.advanceTimersByTime(600))
    await userEvent.click(timeline())
    act(() => vi.advanceTimersByTime(400))

    expect(clock(line())).toBe("1:01")
    expect(clock(row("mon-1"))).toBe("1:01")
  })

  it("shows the first of several live items and counts the rest", async () => {
    await mount({
      messages: [runReply()],
      view: { monitors: [runMonitor(), secondMonitor()] },
      runs: [run(), run({ id: "run-2" })],
    })

    expect(line()).toHaveTextContent("cfg.yaml")
    expect(line()).toHaveTextContent("+1 more")
    expect(line()).not.toHaveTextContent("second.yaml")
  })

  it("counts and leads with live runs only, whatever the monitor still says", async () => {
    await mount({
      messages: [runReply()],
      view: {
        monitors: [
          runMonitor({ run_status: "QUEUED" }),
          secondMonitor(),
          runMonitor({ id: "mon-3", subject_id: "run-3", name: "third.yaml" }),
        ],
      },
      runs: [run({ status: "COMPLETED" }), run({ id: "run-2" }), run({ id: "run-3" })],
    })

    await waitFor(() => expect(line()).toHaveTextContent("second.yaml"))
    expect(line()).toHaveTextContent("+1 more")
  })

  it("shows a blocking branch while the turn streams, ahead of the watches", async () => {
    const spawn = call("p1", "bundle_review", {
      summary: "",
      target: { edge: "spawn", node: { id: "bundle_review", title: "Bundle review" } },
    })
    await mount({
      messages: [runReply(), reply("a2", [spawn], { status: "streaming" })],
      view: { monitors: [runMonitor()] },
    })

    expect(line()).toHaveTextContent("Bundle review")
    expect(line()).toHaveTextContent("Running")
    expect(line()).toHaveTextContent("+1 more")
    expect(line()).not.toHaveTextContent(/\d:\d\d/)
  })

  it("unfolds a folded timeline and scrolls to the row on a click", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView")
    await mount({ messages: [runReply()], view: { monitors: [runMonitor()] } })
    expect(timeline()).toHaveAttribute("aria-expanded", "false")

    await userEvent.click(within(line()!).getByRole("button"))

    expect(timeline()).toHaveAttribute("aria-expanded", "true")
    await waitFor(() => expect(scroll).toHaveBeenCalledWith({ block: "center" }))
    expect(scroll.mock.contexts.at(-1)).toBe(row("mon-1"))

    // A second click reaches the row again, folded in between.
    await userEvent.click(timeline())
    expect(row("mon-1")).toBeNull()
    await userEvent.click(within(line()!).getByRole("button"))
    await waitFor(() => expect(scroll.mock.contexts.at(-1)).toBe(row("mon-1")))
  })

  it("scrolls to a branch's row", async () => {
    const scroll = vi.spyOn(Element.prototype, "scrollIntoView")
    const spawn = call("p1", "bundle_review", {
      summary: "",
      target: { edge: "spawn", node: { id: "bundle_review", title: "Bundle review" } },
    })
    await mount({ messages: [reply("a1", [spawn], { status: "streaming" })] })

    await userEvent.click(within(line()!).getByRole("button"))

    await waitFor(() => expect(scroll.mock.contexts.at(-1)).toBe(row("p1")))
    expect(row("p1")).toHaveTextContent("Bundle review")
  })

  it("opens the run tab of a run without a row", async () => {
    useLayoutStore.getState().setActiveProject("p1")
    await mount({ view: { monitors: [runMonitor()] } })
    await waitFor(() => expect(line()).toHaveTextContent("14 of 38 jobs"))

    await userEvent.click(within(line()!).getByRole("button"))

    expect(JSON.stringify(useLayoutStore.getState().projects.p1)).toContain("run-1")
  })

  it("is inert for a gone run without a row", async () => {
    await mount({ view: { monitors: [goneMonitor()] }, runs: [] })

    expect(line()).toHaveTextContent("cfg.yaml")
    expect(within(line()!).queryByRole("button")).toBeNull()
  })
})

describe("following the thread", () => {
  /** Stubs a 600px scroller and a ResizeObserver that fires, as jsdom has no layout. */
  function stubConversationLayout() {
    const observers: ResizeObserverCallback[] = []
    vi.stubGlobal(
      "ResizeObserver",
      class {
        constructor(cb: ResizeObserverCallback) {
          observers.push(cb)
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    )
    let scrollTop = 0
    let total = 0
    return (next: number) => {
      total = next
      const content = document.querySelector<HTMLElement>('[data-slot="ai-conversation-content"]')!
      const scroller = content.parentElement!
      Object.defineProperties(scroller, {
        clientHeight: { configurable: true, get: () => 600 },
        scrollHeight: { configurable: true, get: () => total },
        scrollTop: {
          configurable: true,
          get: () => scrollTop,
          set: (v: number) => {
            scrollTop = Math.max(0, Math.min(v, total - 600))
            // As in a browser, the event follows the assignment, so the library can ignore its own scrolls.
            queueMicrotask(() => scroller.dispatchEvent(new Event("scroll")))
          },
        },
      })
      act(() => {
        for (const cb of observers) {
          cb([{ contentRect: { height: total } } as ResizeObserverEntry], {} as ResizeObserver)
        }
      })
      return scroller
    }
  }

  const later = () => act(() => new Promise((resolve) => setTimeout(resolve, 100)))

  it("lets go of the bottom on a click, so the unfold does not snap back", async () => {
    const layout = stubConversationLayout()
    await mount({ messages: [runReply()], view: { monitors: [runMonitor()] } })
    const scroller = layout(2000)
    // The follow aims a pixel short of the bottom, and late frames can overshoot onto it.
    await waitFor(() => expect(scroller.scrollTop).toBeGreaterThan(1398.5), { timeout: 3000 })

    await userEvent.click(within(line()!).getByRole("button"))
    layout(2400)
    await later()

    // Still within the old 2000px of content, where following would head for the new end.
    expect(scroller.scrollTop).toBeLessThanOrEqual(1400)
  })
})

describe("watch row", () => {
  const unfold = () => userEvent.click(timeline())

  it("sits under the call that started the run, with its jobs and clock", async () => {
    await mount({ messages: [runReply()], view: { monitors: [runMonitor()] } })
    await unfold()

    await waitFor(() => expect(row("mon-1")).toHaveTextContent("14 of 38 jobs"))
    expect(row("mon-1")).toHaveTextContent("Watching")
    expect(row("mon-1")).toHaveTextContent("cfg.yaml")
    const clock = within(row("mon-1")!).getByText(/\d:\d\d/)
    expect(clock).toHaveAttribute("aria-live", "off")
    expect(within(row("mon-1")!).getByRole("img", { name: "Running" })).toBeTruthy()
    expect(row("mon-1")!.previousElementSibling).toHaveTextContent("Started a run")
  })

  it("sits in the newest reply that armed it", async () => {
    const watched = reply("a2", [call("t9", "monitor", { args: { subject_id: "run-1" } })])
    await mount({ messages: [runReply(), watched], view: { monitors: [runMonitor()] } })
    for (const header of screen.getAllByRole("button", { name: /^Worked/ })) {
      await userEvent.click(header)
    }

    expect(document.querySelectorAll('[data-row-id="mon-1"]')).toHaveLength(1)
    expect(row("mon-1")!.previousElementSibling).toHaveTextContent("Watched")
  })

  it.each([
    ["the start call whose result names the run", '{"run_id": "run-1"}', "Started a run"],
    ["the last start call when no result names it", "", "Submitted"],
  ])("sits under %s", async (_, summary, verb) => {
    const parts = [
      call("t1", "run_config", { summary }),
      call("t2", "submit_bundle", { summary: "" }),
      changeCard("run-1"),
    ]
    await mount({ messages: [reply("a1", parts)], view: { monitors: [runMonitor()] } })
    await unfold()

    expect(row("mon-1")!.previousElementSibling).toHaveTextContent(verb)
  })

  it("is absent for a monitor no reply armed", async () => {
    const unrelated = reply("a1", [call("t1", "monitor", { args: { subject_id: "run-9" } })])
    await mount({ messages: [unrelated], view: { monitors: [runMonitor()] } })
    await unfold()

    expect(screen.getByText("Watched")).toBeTruthy()
    expect(row("mon-1")).toBeNull()
  })

  it("shows no job count for a run without a total", async () => {
    await mount({
      messages: [runReply()],
      view: { monitors: [runMonitor()] },
      runs: [run({ jobs_finished: null, total_job_count: null })],
    })
    await unfold()

    await waitFor(() => expect(line()).toHaveTextContent("Running"))
    expect(row("mon-1")).not.toHaveTextContent("jobs")
  })

  it("freezes a settled run watch on its status, without a spinner", async () => {
    await mount({
      messages: [runReply()],
      view: { monitors: [runMonitor({ state: "fired", settled_at: "2026-08-17T09:00:05Z" })] },
      runs: [run({ status: "COMPLETED" })],
    })
    await unfold()

    await waitFor(() => expect(row("mon-1")).toHaveTextContent("Completed"))
    expect(row("mon-1")).toHaveTextContent("0:05")
    expect(within(row("mon-1")!).queryByRole("img", { name: "Running" })).toBeNull()
  })

  it.each(["listed", "unlisted"])(
    "drops an armed watch whose %s run has finished and stops its clock",
    async (where) => {
      const finished = run({ status: "COMPLETED", completed_at: "2026-08-17T09:00:07Z" })
      if (where === "unlisted") http.route("/api/v1/runs/run-1", finished, 200)
      const step = {
        id: "st1",
        node: { id: "study_bundle", title: "Bundle" },
        next: { id: "study_results", title: "Results" },
      }
      await mount({
        messages: [runReply({ step })],
        view: { monitors: [runMonitor({ run_status: "QUEUED" })] },
        runs: where === "listed" ? [finished] : [],
      })
      await unfold()

      await waitFor(() => expect(row("mon-1")).toHaveTextContent("Completed"))
      expect(row("mon-1")).toHaveTextContent("0:07")
      expect(within(row("mon-1")!).queryByRole("img", { name: "Running" })).toBeNull()
      expect(line()).toBeNull()
      expect(screen.queryByText("Results")).toBeNull()
    },
  )

  it.each([
    ["expired", "Timed out"],
    ["fired", "Done"],
  ] as const)("says how a %s watch of a gone run ended", async (state, label) => {
    await mount({
      messages: [runReply()],
      view: { monitors: [goneMonitor({ state, settled_at: "2026-08-17T09:00:05Z" })] },
      runs: [],
    })
    await unfold()

    expect(row("mon-1")).toHaveTextContent(label)
    expect(row("mon-1")).toHaveTextContent("0:05")
    expect(line()).toBeNull()
  })
})

describe("waiting step", () => {
  const step = {
    id: "st1",
    node: { id: "study_bundle", title: "Bundle" },
    next: { id: "study_results", title: "Results" },
  }

  it("shows with the live run of the last reply and goes with it", async () => {
    await mount({ messages: [runReply({ step })], view: { monitors: [runMonitor()] } })
    await userEvent.click(timeline())

    expect(screen.getByText("Results")).toBeTruthy()
    expect(screen.getByText("waits for the run")).toBeTruthy()

    frame([runMonitor({ state: "fired", settled_at: "2026-08-17T09:00:05Z" })])
    await waitFor(() => expect(screen.queryByText("Results")).toBeNull())
  })

  it("stays off a streaming reply", async () => {
    await mount({
      messages: [runReply({ step, status: "streaming" })],
      view: { monitors: [runMonitor()] },
    })

    expect(row("mon-1")).not.toBeNull()
    expect(screen.queryByText("Results")).toBeNull()
  })

  it("stays off a reply that another reply follows", async () => {
    await mount({
      messages: [runReply({ step }), reply("a2", [call("t2", "read_file")], { step })],
      view: { monitors: [runMonitor()] },
    })
    for (const header of screen.getAllByRole("button", { name: /^Work(ed|ing)/ })) {
      await userEvent.click(header)
    }

    expect(row("mon-1")).not.toBeNull()
    expect(screen.queryByText("Results")).toBeNull()
  })
})
