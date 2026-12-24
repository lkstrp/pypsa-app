/** The work timeline as the thread renders it. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { agentKeys } from "@/lib/api/queries"
import type { MessagePart, ToolCallPart } from "@/lib/api/types"
import { RUN, renderApp } from "@/test/query-harness"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { ChatMessage } from "./ChatMessage"
import {
  assistantMessage,
  eventMessage,
  http,
  installChatPaneLifecycle,
  settled,
  setup,
  source,
  streamingMessage,
  toolCall,
  userMessage,
} from "./chat-pane.test.fixtures"
import type { TurnView } from "./turn"

const call = (id: string, name: string, over: Partial<ToolCallPart> = {}): ToolCallPart => ({
  type: "tool-call",
  id,
  name,
  args: {},
  summary: "ok",
  ...over,
})

const spawn = (id: string, title: string, over: Partial<ToolCallPart> = {}): ToolCallPart =>
  call(id, "bundle_review", {
    target: { edge: "spawn", node: { id: "bundle_review", title } },
    ...over,
  })

const next = (id: string, title: string | null, over: Partial<ToolCallPart> = {}): ToolCallPart =>
  call(id, "study_bundle", {
    target: { edge: "next", node: { id: "study_bundle", title } },
    summary: '{"handed_over_to": "study_bundle"}',
    ...over,
  })

type Report = Extract<MessagePart, { type: "branch-report" }>

const report = (callId: string, over: Partial<Report> = {}): Report => ({
  type: "branch-report",
  call_id: callId,
  node: { id: "bundle_review", title: "Bundle review" },
  outcome: "reported",
  partial: false,
  summary: "One change cannot take effect.",
  ...over,
})

const text = (value: string): MessagePart => ({ type: "text", text: value })

const step = (title: string | null, id = "st1") => ({
  id,
  node: { id: "node", title },
  next: null,
})

const turn = (parts: MessagePart[], over: Partial<TurnView> = {}): TurnView => ({
  id: "m1",
  sessionId: "s1",
  role: "assistant",
  status: "complete",
  createdAt: "2026-08-17T09:30:00Z",
  completedAt: "2026-08-17T09:30:48Z",
  parts,
  ...over,
})

installChatPaneLifecycle()

const render = (view: TurnView) => renderApp(<ChatMessage view={view} />, { stub: http })

/** The folded or unfolded timeline's header, which toggles it. */
const header = () => screen.getByRole("button", { name: /^Work(ed|ing)/ })
const unfold = () => userEvent.click(header())
const rail = () => document.querySelector<HTMLElement>('[data-slot="rail"]')!
const branchRail = () =>
  document.querySelector<HTMLElement>('[data-slot="rail"][data-variant="dashed"]')!
const rowButton = (name: RegExp) => screen.getByRole("button", { name })

describe("timeline rows", () => {
  it("says each call in plain words and falls back to the tool's name", async () => {
    render(
      turn([
        call("t1", "read_file", { args: { path: "config/config.yaml" } }),
        call("t2", "list_networks"),
        call("t3", "submit_bundle"),
        call("t4", "frobnicate"),
        call("t5", "mcp__docs__search"),
        call("t6", "write_bundle", { args: { bundle: { runs: [] } } }),
      ]),
    )
    await unfold()

    expect(screen.getByText("Read")).toBeInTheDocument()
    expect(screen.getByText("config/config.yaml")).toBeInTheDocument()
    expect(screen.getByText("Listed networks")).toBeInTheDocument()
    expect(screen.getByText("Submitted")).toBeInTheDocument()
    expect(screen.getByText("frobnicate")).toBeInTheDocument()
    expect(screen.getByText("mcp__docs__search")).toBeInTheDocument()
    expect(screen.getByText("Wrote the bundle")).toBeInTheDocument()
    expect(screen.queryByText("read_file")).toBeNull()
  })

  it("leaves the object's length to the row and takes only its first line", async () => {
    const path = "results/scenarios/high-demand-low-wind/networks/base_s_39_elec_2030.nc"
    render(
      turn([
        call("t1", "read_file", { args: { path } }),
        call("t2", "run_python", { args: { code: "import pypsa\nn = pypsa.Network()" } }),
      ]),
    )
    await unfold()

    expect(screen.getByText(path)).toBeInTheDocument()
    expect(screen.getByText("import pypsa")).toBeInTheDocument()
  })

  it("never shows a bare UUID as a row's object, only in its unfold", async () => {
    const id = "7f9c2ba4-e88f-4b1a-9c3d-2a1b5d6e8f10"
    render(
      turn([
        call("t1", "monitor", { args: { subject_id: id } }),
        call("t2", "attach_run", { args: { run_id: id, name: "base case" } }),
      ]),
    )
    await unfold()
    expect(screen.queryByText(id)).toBeNull()
    expect(screen.getByText("base case")).toBeInTheDocument()

    await userEvent.click(rowButton(/Watched/))

    expect(screen.getByText(new RegExp(id))).toBeInTheDocument()
  })

  it("unfolds a row to its arguments and result", async () => {
    render(
      turn([
        call("t1", "list_networks", {
          args: { limit: 5 },
          summary: "3 networks",
        }),
      ]),
    )
    await unfold()
    expect(screen.queryByText(/"limit": 5/)).toBeNull()

    await userEvent.click(rowButton(/Listed networks/))

    expect(screen.getByText(/"limit": 5/)).toBeInTheDocument()
    expect(screen.getByText("3 networks")).toBeInTheDocument()
  })

  it("says where a handover led, and when it left the study", async () => {
    render(turn([next("t1", "Bundle"), next("t2", null)]))
    await unfold()

    expect(screen.getByText("Moved on to Bundle")).toBeInTheDocument()
    expect(screen.getByText("Left the study")).toBeInTheDocument()
  })

  it("keeps a refused handover as an ordinary row", async () => {
    render(turn([next("t1", "Bundle", { summary: "The specs are not settled." })]))
    await unfold()

    expect(screen.queryByText("Moved on to Bundle")).toBeNull()
    await userEvent.click(rowButton(/study_bundle/))
    expect(screen.getByText("The specs are not settled.")).toBeInTheDocument()
  })
})

describe("timeline branches", () => {
  beforeEach(() => http.route("/api/v1/agent/sessions/s1/study", { study: null }))

  const review = [
    spawn("p1", "Bundle review"),
    report("p1", {
      dry_run_ok: true,
      findings: [
        {
          severity: "blocking",
          target: "solving.threads",
          problem: "Eight threads exceed four cores.",
          evidence: "config/config.yaml:12",
          fix: {
            file: "config/scenarios.yaml",
            key: "solving.threads",
            old_value: "8",
            new_value: "4",
            why: "the partition has four cores",
          },
        },
      ],
    }),
  ]

  it("nests a branch's calls under its title with the report as the last row", async () => {
    render(
      turn([
        spawn("p1", "Bundle review"),
        call("c1", "read_file", { parent_id: "p1", args: { path: "a.yaml" } }),
        call("c2", "run_shell", { parent_id: "p1" }),
        report("p1", { dry_run_ok: true }),
        call("t2", "submit_bundle"),
      ]),
    )
    await unfold()

    const branch = branchRail()
    const content = branch.textContent ?? ""
    const at = (s: string) => content.indexOf(s)
    expect(at("Bundle review")).toBeGreaterThanOrEqual(0)
    expect(at("Read")).toBeGreaterThan(at("Bundle review"))
    expect(at("Ran")).toBeGreaterThan(at("Read"))
    expect(at("One change cannot take effect.")).toBeGreaterThan(at("a.yaml"))
    expect(content.endsWith("One change cannot take effect.")).toBe(true)
    expect(within(branch).queryByText("Submitted")).toBeNull()
    expect(screen.getByText("Submitted")).toBeInTheDocument()
  })

  it("keeps a call whose parent is missing on the main rail", async () => {
    render(turn([call("c9", "read_file", { parent_id: "gone" })]))
    await unfold()

    expect(branchRail()).toBeNull()
    expect(screen.getByText("Read")).toBeInTheDocument()
  })

  it("unfolds the report to its finding, evidence and fix", async () => {
    render(turn(review))
    await unfold()
    expect(screen.queryByText("Eight threads exceed four cores.")).toBeNull()

    await userEvent.click(rowButton(/One change cannot take effect/))

    expect(screen.getByText("Eight threads exceed four cores.")).toBeInTheDocument()
    expect(screen.getByText("config/config.yaml:12")).toBeInTheDocument()
    expect(screen.getByText("Blocking")).toBeInTheDocument()
    expect(screen.getByText("config/scenarios.yaml")).toBeInTheDocument()
    expect(screen.getByText(/the partition has four cores/)).toBeInTheDocument()
    // The header and the unfolded report each carry the badge.
    expect(screen.getAllByText("Dry run passed")).toHaveLength(2)
  })

  it.each([
    ["reported", null, "Done"],
    ["reported", true, "Dry run passed"],
    ["reported", false, "Dry run failed"],
    ["declined", null, "No result"],
    ["failed", null, "Failed"],
  ] as const)("heads a %s branch with its state (dry run %s)", async (outcome, ok, label) => {
    render(turn([spawn("p1", "Diagnosis"), report("p1", { outcome, dry_run_ok: ok })]))
    await unfold()

    expect(within(branchRail()).getByText(label)).toBeInTheDocument()
  })

  it("heads a review that was cut short with that, not with its dry run", async () => {
    render(turn([spawn("p1", "Bundle review"), report("p1", { partial: true, dry_run_ok: true })]))
    await unfold()

    expect(within(branchRail()).getByText("Cut short")).toBeInTheDocument()
    expect(within(branchRail()).queryByText("Dry run passed")).toBeNull()
  })

  it.each([
    ["marks", "the bundle changed since", false, "One change cannot take effect.", true, true],
    ["marks", "it named no dry run", false, "One change cannot take effect.", null, true],
    ["leaves", "it is current", true, "One change cannot take effect.", true, false],
    ["leaves", "another one is stored", false, "All good now.", true, false],
  ])("%s a review when %s", async (_, __, current, stored, ok, stale) => {
    http.route("/api/v1/agent/sessions/s1/study", {
      study: {
        id: "st1",
        stage: "post-oracle",
        specs: {},
        bundle: {},
        review: {
          outcome: "reviewed",
          plain_summary: stored,
          dry_run_ok: !!ok,
          dry_run_tail: "",
        },
        review_current: current,
      },
    })
    const { client } = render(
      turn([spawn("p1", "Bundle review"), report("p1", { dry_run_ok: ok })]),
    )
    await unfold()

    await waitFor(() => expect(client.getQueryData(agentKeys.study("s1"))).toBeDefined())
    if (stale) expect(await within(branchRail()).findByText("Stale")).toBeInTheDocument()
    else expect(within(branchRail()).queryByText("Stale")).toBeNull()
    expect(within(branchRail()).getByText(ok ? "Dry run passed" : "Done")).toBeInTheDocument()
  })

  it("shows a branch without a report as running while streaming", () => {
    render(
      turn([spawn("p1", "Diagnosis", { summary: "" })], {
        status: "streaming",
      }),
    )

    expect(within(branchRail()).getByRole("img", { name: "Running" })).toBeInTheDocument()
  })

  it("shows a branch without a report as stopped once the turn settled", async () => {
    render(
      turn([spawn("p1", "Diagnosis", { summary: "" })], {
        status: "cancelled",
      }),
    )
    await unfold()

    expect(within(branchRail()).getByText("Stopped")).toBeInTheDocument()
  })

  it("shows a spawn call with a result and no report as failed, with what it got", async () => {
    render(
      turn([
        spawn("p1", "Diagnosis", {
          args: { run: "r1" },
          summary: "Unknown run.",
        }),
      ]),
    )
    await unfold()
    expect(within(branchRail()).getByText("Failed")).toBeInTheDocument()

    await userEvent.click(rowButton(/Diagnosis/))

    expect(screen.getByText(/"run": "r1"/)).toBeInTheDocument()
    expect(screen.getByText("Unknown run.")).toBeInTheDocument()
  })
})

describe("timeline steps and placement", () => {
  it("opens a study reply's rail with the step's title and the reply's duration", async () => {
    render(turn([call("t1", "read_file")], { step: step("Scope") }))
    await unfold()

    expect(within(rail()).getByText("Scope")).toBeInTheDocument()
    expect(within(rail()).getByText("48s")).toBeInTheDocument()
  })

  it("shows no step for a chat reply", async () => {
    render(turn([call("t1", "read_file")], { step: step(null) }))
    await unfold()

    expect(document.querySelector('[data-slot="rail-step"]')).toBeNull()
  })

  it("sits after the text that preceded its first call", () => {
    render(turn([text("Before."), call("t1", "read_file"), text("After.")]))

    const content = document.body.textContent ?? ""
    expect(content.indexOf("Before.")).toBeLessThan(content.indexOf("Worked"))
    expect(content.indexOf("Worked")).toBeLessThan(content.indexOf("After."))
  })

  it.each([
    ["before its first tool call", []],
    ["once that call arrives", [call("t1", "read_file", { summary: "" })]],
  ])("sits after a study reply's opening text %s", (_, calls) => {
    render(turn([text("Scoping."), ...calls], { step: step("Scope"), status: "streaming" }))

    const content = document.body.textContent ?? ""
    expect(content.indexOf("Scoping.")).toBeLessThan(content.indexOf("Working"))
  })

  it("is absent from a chat reply without tool calls", () => {
    render(turn([text("Hello.")], { step: step(null) }))

    expect(screen.queryByRole("button", { name: /^Work/ })).toBeNull()
  })
})

describe("folded line", () => {
  it.each([
    [[call("t1", "read_file")], "Worked 48s · 1 tool"],
    [[next("t1", "Bundle")], "Worked 48s"],
    [
      [
        spawn("p1", "Bundle review"),
        call("c1", "read_file", { parent_id: "p1" }),
        call("t1", "read_file"),
        next("t2", "Bundle"),
        call("t3", "read_file"),
      ],
      "Worked 48s · 3 tools",
    ],
  ])("counts the tool rows", (parts, line) => {
    render(turn(parts))

    expect(header()).toHaveTextContent(new RegExp(`^${line}$`))
  })

  it("shows no duration for an interrupted turn", async () => {
    render(
      turn([call("t1", "read_file")], {
        status: "interrupted",
        step: step("Scope"),
      }),
    )

    expect(header()).toHaveTextContent(/^Worked · 1 tool$/)
    await unfold()
    expect(screen.queryByText("48s")).toBeNull()
  })

  it("folds a stopped turn and keeps its status line", () => {
    render(turn([call("t1", "read_file")], { status: "cancelled" }))

    expect(header()).toHaveAttribute("aria-expanded", "false")
    expect(screen.queryByText("Read")).toBeNull()
    expect(screen.getByText("Stopped")).toBeInTheDocument()
  })
})

describe("timeline while the turn streams", () => {
  const part = (index: number, value: MessagePart) => ({
    event: "part" as const,
    message_id: "m2",
    index,
    part: value,
  })

  const settle = () =>
    act(() =>
      source().emit({
        event: "message",
        message: assistantMessage({
          completed_at: "2026-08-17T09:30:48Z",
          parts: {
            version: 1,
            parts: [call("t1", "list_networks", { summary: "3" })],
          },
        }),
      }),
    )

  it("is open while streaming, folds once settled and unfolds on click", async () => {
    ScriptedEventSource.script = [part(0, toolCall("t1", "list_networks"))]
    setup({ messages: [streamingMessage] })

    expect(await screen.findByText("Listed networks")).toBeInTheDocument()
    expect(header()).toHaveTextContent("Working")
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()

    // Whatever the reader did during the stream, the settled turn folds.
    await userEvent.click(header())
    await userEvent.click(header())
    await settled()
    settle()

    await waitFor(() => expect(header()).toHaveTextContent("Worked 48s · 1 tool"))
    expect(screen.queryByText("Listed networks")).toBeNull()

    await unfold()
    expect(screen.getByText("Listed networks")).toBeInTheDocument()
  })

  it("shows the thinking logo until the reply has something to show", async () => {
    setup({ messages: [streamingMessage] })

    expect(await screen.findByRole("status", { name: "Thinking" })).toBeInTheDocument()
    await settled()
    act(() => source().emit(part(0, toolCall("t1", "list_networks"))))

    await waitFor(() => expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull())
  })

  it("shows a study step instead of the thinking logo", async () => {
    setup({ messages: [{ ...streamingMessage, step: step("Results") }] })

    expect(await screen.findByText("Results")).toBeInTheDocument()
    expect(screen.queryByRole("status", { name: "Thinking" })).toBeNull()
  })
})

describe("handover line", () => {
  const note = (value: string, id: string, stepId: string) =>
    eventMessage({
      id,
      step: step("Bundle", stepId),
      parts: { version: 1, parts: [text(value)] },
    })

  it("leaves out a note the new step's dot already says, and keeps other events", async () => {
    setup({
      runs: [{ ...RUN, id: "r1" }],
      messages: [
        userMessage("Go.", { step: step("Scope", "st1") }),
        note("Handed over to the bundle.", "e1", "st2"),
        assistantMessage({ id: "a1", step: step("Bundle", "st2") }),
        note("The run finished.", "e2", "st2"),
        assistantMessage({ id: "a2", step: step("Bundle", "st2") }),
        eventMessage({
          id: "e3",
          step: step("Results", "st3"),
          parts: {
            version: 1,
            parts: [text("cfg.yaml settled."), { type: "run-ref", run_id: "r1", name: "cfg" }],
          },
        }),
      ],
    })

    expect(await screen.findByText("The run finished.")).toBeInTheDocument()
    expect(screen.queryByText("Handed over to the bundle.")).toBeNull()
    // The chip turns into a link once the run is read, so look it up again.
    await waitFor(() => expect(screen.getByRole("link", { name: /cfg/ })).toBeInTheDocument())
  })

  it("keeps the note of a handover to a step that shows no dot", async () => {
    setup({
      messages: [
        assistantMessage({ id: "a1", step: step("Results", "st1") }),
        eventMessage({
          id: "e1",
          step: step(null, "st2"),
          parts: { version: 1, parts: [text("Left the study.")] },
        }),
        assistantMessage({ id: "a2", step: step(null, "st2") }),
      ],
    })

    expect(await screen.findByText("Left the study.")).toBeInTheDocument()
  })
})
