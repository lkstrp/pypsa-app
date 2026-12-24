/**
 * Captures the `asst-*` board states into `frontend/screenshots/` via `make screenshots`.
 * Threads are stubbed by `stubAssistantSession`, and it is not part of `make test-e2e` or CI.
 */
import fs from "node:fs"
import path from "node:path"
import { randomUUID } from "node:crypto"
import { expect, test, type Locator, type Page } from "@playwright/test"

import {
  stubAssistantSession,
  type AssistantSessionStub,
  type StubMessage,
} from "../helpers/assistant"

const OUTPUT_DIR = path.join(__dirname, "..", "..", "frontend", "screenshots")

const VIEWPORTS = [
  { width: 1280, height: 800 },
  { width: 1920, height: 1080 },
]
const SCHEMES = ["light", "dark"] as const

/**
 * Waits for network idle plus a pause that covers `Spinner`'s show delay.
 */
async function settle(page: Page, idle = true) {
  // A request held open on purpose never lets the network go quiet.
  if (idle) await page.waitForLoadState("networkidle")
  await page.waitForTimeout(300)
}

/** Captures `stem` at every viewport and colour scheme, running `prepare` first. */
async function captureAll(page: Page, stem: string, prepare?: () => Promise<void>, idle = true) {
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    for (const colorScheme of SCHEMES) {
      await page.emulateMedia({ colorScheme })
      if (prepare) await prepare()
      await settle(page, idle)
      await page.screenshot({
        path: path.join(OUTPUT_DIR, `${stem}-${viewport.width}-${colorScheme}.png`),
        animations: "disabled",
      })
    }
  }
}

const text = (t: string) => ({ type: "text", text: t })
const user = (t: string): StubMessage => ({ role: "user", parts: [text(t)] })
const assistant = (parts: object[], extra: Partial<StubMessage> = {}): StubMessage => ({
  role: "assistant",
  parts,
  ...extra,
})
const tool = (
  id: string,
  name: string,
  args: Record<string, string> = {},
  summary = "Done.",
  extra: object = {},
) => ({ type: "tool-call", id, name, args, summary, ...extra })
const question = (id: string, key: string, q: string, labels: string[]) => ({
  id,
  key,
  kind: "choice",
  multiple: false,
  question: q,
  options: labels.map((label, i) => ({
    value: label.toLowerCase(),
    label,
    default: i === 0,
  })),
})

let projectId: string

test.beforeEach(async ({ page, request }) => {
  fs.mkdirSync(OUTPUT_DIR, { recursive: true })
  await page.addInitScript(() => {
    window.localStorage.setItem("pypsa-dev-banner-dismissed", "1")
  })
  const created = await request.post("/api/v1/projects/", {
    data: { name: `Assistant screenshots ${randomUUID().slice(0, 8)}` },
  })
  expect(created.status(), await created.text()).toBe(201)
  projectId = ((await created.json()) as { id: string }).id
})

/** Stubs `session` on the seeded project and opens it, returning once the column shows. */
async function open(page: Page, session: Omit<AssistantSessionStub, "projectId" | "name">) {
  const stub = await stubAssistantSession(page, {
    projectId,
    name: "Assistant screenshots",
    ...session,
  })
  await page.goto(`/projects/${projectId}`)
  return stub
}

test("idle", async ({ page }) => {
  await open(page, { messages: [] })
  await expect(page.getByPlaceholder(/Ask|Describe a question/).first()).toBeVisible()
  await captureAll(page, "asst-idle")
})

test("working", async ({ page }) => {
  await open(page, {
    messages: [
      user("Which lines are congested in the German network?"),
      assistant(
        [
          text("Let me look at the line loadings."),
          tool("t1", "read_file", { path: "results/statistics.csv" }),
          tool("t2", "run_python", { code: "n.lines_t.p0.abs().max()" }, ""),
        ],
        { status: "streaming" },
      ),
    ],
  })
  await expect(page.getByText("Working").first()).toBeVisible()
  await captureAll(page, "asst-working")
})

test("ask-inline", async ({ page }) => {
  const answered = [
    question("q1", "scope", "Which scenario should I compare?", ["Base", "Low gas price"]),
  ]
  const live = [
    question("q2", "metric", "Which metric matters most?", ["System cost", "Emissions"]),
    question("q3", "year", "Which year?", ["2030", "2040"]),
  ]
  await open(page, {
    messages: [
      user("Compare the scenarios"),
      assistant([text("One question first."), { type: "ask", questions: answered }]),
      {
        role: "user",
        parts: [
          {
            type: "answer",
            key: "scope",
            question_id: "q1",
            values: ["base"],
            other: false,
          },
        ],
      },
      assistant([text("Two more."), { type: "ask", questions: live }]),
    ],
  })
  await expect(page.getByText("Which metric matters most?").first()).toBeVisible()
  await captureAll(page, "asst-ask-inline")
})

test("error", async ({ page }) => {
  await open(page, {
    messages: [
      user("Summarise the last run"),
      assistant([], {
        status: "error",
        failure: {
          kind: "provider",
          message: "The model endpoint returned 502: upstream request timed out.",
          status: 502,
        },
      }),
    ],
  })
  await expect(page.getByRole("button", { name: "Retry" }).first()).toBeVisible()
  await captureAll(page, "asst-error")
})

test("long", async ({ page }) => {
  const turns = Array.from({ length: 6 }, (_, i) => [
    user(`Question ${i + 1} about the network and its congestion`),
    assistant([
      text(`Answer ${i + 1}: the German side carries most of the congestion rent. `.repeat(3)),
      ...(i === 2 ? [{ type: "compaction" }] : []),
    ]),
  ]).flat()
  await open(page, { messages: turns })
  await expect(page.getByText("Answer 6").first()).toBeVisible()
  await captureAll(page, "asst-long")
})

test("markdown", async ({ page }) => {
  const network =
    "pypsa_eur_elec_s_128_ll_v1.5_opt_with_an_unbroken_name_that_has_no_break_points_and_runs_well_past_the_width_of_the_column.nc"
  await open(page, {
    messages: [
      user(
        `Compare the capacity expansion of ${network} against the base case and tell me where the cost difference comes from, split by carrier. `.repeat(
          3,
        ),
      ),
      assistant([
        text(
          [
            "## Capacity by carrier",
            "",
            "| Carrier | Capacity (GW) | Cost (EUR/MWh) | Note |",
            "| --- | --- | --- | --- |",
            "| Solar | 112 | 38.5 | Built where the resource is best, mostly in the south |",
            "| Onshore wind | 87 | 41.2 | Limited by the land-use constraint |",
            "| Gas | 24 | 96.0 | Kept as backup |",
            "",
            "The cost gap comes from three places:",
            "",
            "- Solar and wind replace gas generation",
            "- Storage shifts energy between days",
            "  - batteries for the daily cycle",
            "- Transmission relieves the congested corridors",
            "",
            "```python",
            "n.statistics.optimal_capacity(groupby='carrier')",
            "n.statistics.energy_balance()",
            "```",
          ].join("\n"),
        ),
      ]),
    ],
  })
  await expect(page.getByRole("table").first()).toBeVisible()
  await captureAll(page, "asst-markdown")
  const row = page.getByRole("row", { name: /Onshore wind/ }).first()
  await captureAll(page, "asst-markdown-table-hover", async () => {
    await row.hover()
  })
})

test("gate", async ({ page }) => {
  await open(page, { messages: [], agent: "unconfigured" })
  await expect(page.getByText(/model/i).first()).toBeVisible()
  await captureAll(page, "asst-gate")
})

test("loading", async ({ page }) => {
  await open(page, { messages: [] })
  // Registered after the stub, so it wins; the request never answers.
  await page.route(/\/api\/v1\/agent\/sessions\/(\?.*)?$/, () => new Promise<void>(() => {}))
  await page.reload()
  await expect(page.getByTestId("panel-loading")).toBeVisible()
  await captureAll(page, "asst-loading", undefined, false)
})

test("gone", async ({ page }) => {
  const { sessionId } = await open(page, {
    messages: [user("Hello"), assistant([text("Hi there.")])],
  })
  await page.route(new RegExp(`/api/v1/agent/sessions/${sessionId}$`), (route) =>
    route.fulfill({ status: 404, json: { detail: "Session not found" } }),
  )
  await page.reload()
  await captureAll(page, "asst-gone")
})

test("popovers", async ({ page }) => {
  await open(page, {
    messages: [user("Hello"), assistant([text("Hi there.")])],
  })
  await expect(page.getByText("Hi there.").first()).toBeVisible()
  await captureAll(page, "asst-popovers-history", async () => {
    await page.keyboard.press("Escape")
    await page.getByRole("button", { name: "History" }).click()
    await page.getByRole("listbox", { name: "Chats" }).waitFor()
  })
})

/** Answers each run of `statuses` by id, since the stack has no such runs. */
async function stubRuns(page: Page, statuses: Record<string, string>) {
  await page.route(/\/api\/v1\/runs\/[0-9a-f-]{36}\/?$/, (route) => {
    const id =
      route
        .request()
        .url()
        .match(/runs\/([0-9a-f-]{36})/)?.[1] ?? ""
    const status = statuses[id]
    if (!status) return route.fulfill({ status: 404, json: { detail: "Run not found" } })
    return route.fulfill({
      json: {
        id,
        status,
        study_id: null,
        workflow: "https://github.com/PyPSA/pypsa-eur",
        backend: { id: randomUUID(), is_active: true, name: "local" },
        created_at: new Date().toISOString(),
        project_id: projectId,
        effective_role: "editor",
        has_config_snapshot: false,
        cancelling: false,
        monitored: status === "RUNNING",
        keep: [],
        cost: { amount: 0, currency: "EUR", unpriced: [] },
        cancelled_for_budget: false,
        core_seconds: null,
        work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
        jobs_finished: 14,
        total_job_count: 38,
      },
    })
  })
}

/** Answers every document read, since the stack has no such documents. */
const stubDocuments = (page: Page) =>
  page.route(/\/api\/v1\/projects\/[0-9a-f-]{36}\/documents\/[0-9a-f-]{36}$/, (route) =>
    route.fulfill({
      json: { id: route.request().url().slice(-36), kind: "report", name: "Report" },
    }),
  )

const secondsFromNow = (s: number) => new Date(Date.now() + s * 1000).toISOString()

const SCOPE = { id: "study_scope", title: "Scope" }
const BUNDLE = { id: "study_bundle", title: "Bundle" }
const RESULTS = { id: "study_results", title: "Results" }
const REVIEW = { id: "bundle_review", title: "Bundle review" }

/** The report every turn card lists as created. */
const REPORT_ID = randomUUID()

const LONG_PATH =
  "data/custom_extendable_carriers/offshore_wind_potentials_by_region_and_water_depth_2030.csv"

const turnCard = (runId: string, extra: object = {}) => ({
  type: "change-card",
  live: false,
  undoable: true,
  restorable: true,
  from_tree: "a",
  to_tree: "b",
  tabs: [
    { kind: "network", id: "results/networks/base.record", action: "opened" },
    { kind: "inputs", id: "test", action: "switched" },
  ],
  runs: [{ run_id: runId, name: "offshore-2030" }],
  documents: [
    {
      document_id: REPORT_ID,
      kind: "report",
      title: "Offshore wind expansion in the German Bight and the Baltic until 2030",
      action: "created",
    },
  ],
  study_steps: ["settle_spec", "write_bundle"],
  files: [
    { path: "config.yaml", status: "modified", additions: 3, deletions: 1 },
    { path: "scripts/solve.py", status: "added", additions: 24, deletions: 0 },
    { path: LONG_PATH, status: "modified", additions: 120, deletions: 48 },
  ],
  ...extra,
})

/** A study of two chained replies, the second with a reviewed bundle and a submitted run. */
function studyThread(runId: string, running: boolean): StubMessage[] {
  const helper = (id: string, name: string, args: Record<string, string>) =>
    tool(id, name, args, "Done.", { parent_id: "review", agent: REVIEW.id })
  return [
    user("How much offshore wind does Germany need by 2030?"),
    assistant(
      [
        text("I will pin down the question before building anything."),
        tool("s1", "get_topic_card", { topic: "offshore-wind-expansion" }),
        tool("s2", "read_file", { path: LONG_PATH }),
        tool("s3", "settle_spec", { key: "question" }),
        tool("s4", "next", {}, '{"handed_over_to": "study_bundle"}', {
          target: { edge: "next", node: BUNDLE },
        }),
      ],
      {
        step: { id: "step-scope", node: SCOPE, next: BUNDLE },
        completed_at: secondsFromNow(21),
      },
    ),
    assistant(
      [
        text("Now the bundle for a 2030 solve."),
        tool("b1", "write_bundle", {}),
        tool("b2", "edit_file", { path: "config.yaml" }),
        tool("review", REVIEW.id, { note: "Check the cost assumptions" }, '{"outcome": "done"}', {
          target: { edge: "spawn", node: REVIEW },
        }),
        helper("h1", "read_bundle", {}),
        helper("h2", "dry_run", { target: "solve_elec_networks" }),
        {
          type: "branch-report",
          call_id: "review",
          node: REVIEW,
          outcome: "reported",
          partial: false,
          summary: "The bundle solves, but one carrier cost looks off.",
          dry_run_ok: true,
          findings: [
            {
              severity: "blocking",
              target: "costs.gas.marginal_cost",
              problem: "The gas price is ten times the scenario's assumption.",
              evidence: "config.yaml sets 350 EUR/MWh, the scenario quotes 35.",
              fix: {
                key: "costs.gas.marginal_cost",
                file: "config.yaml",
                old_value: "350",
                new_value: "35",
                why: "matches the scenario",
              },
            },
          ],
        },
        tool("b3", "submit_bundle", { name: "offshore-2030" }, `{"run_id": "${runId}"}`),
        text("The run is on its way. I will read the results when it finishes."),
        turnCard(runId, { live: running, tabs: [] }),
      ],
      {
        step: { id: "step-bundle", node: BUNDLE, next: RESULTS },
        ...(running ? { status: "streaming" } : { completed_at: secondsFromNow(48) }),
      },
    ),
  ]
}

const watch = (runId: string) => ({
  id: randomUUID(),
  kind: "run",
  name: "offshore-2030",
  subject_id: runId,
  state: "armed",
  run_status: "RUNNING",
  started_at: secondsFromNow(-134),
  settled_at: null,
})

/** Scrolls `target` to `block` of the chat, with the pointer off it so nothing hovers. */
async function scrollTo(page: Page, target: Locator, block: "start" | "center" | "end") {
  await target.evaluate((el, block) => el.scrollIntoView({ block }), block)
  await page.mouse.move(0, 0)
}

test("study-running", async ({ page }) => {
  const runId = randomUUID()
  await stubDocuments(page)
  await stubRuns(page, { [runId]: "RUNNING" })
  await open(page, { messages: studyThread(runId, true), monitors: [watch(runId)] })
  await expect(page.getByText("Working").first()).toBeVisible()
  await expect(page.getByText("14 of 38 jobs").first()).toBeVisible()
  await captureAll(page, "asst-study-running")
})

test("study-settled", async ({ page }) => {
  const runId = randomUUID()
  await stubDocuments(page)
  await stubRuns(page, { [runId]: "RUNNING" })
  await open(page, { messages: studyThread(runId, false), monitors: [watch(runId)] })
  const folded = page.getByRole("button", { name: /^Worked/ })
  await expect(folded).toHaveText([/3 tools/, /5 tools/])
  await expect(page.locator('[data-slot="running-line"]')).toContainText("14 of 38 jobs")
  await captureAll(page, "asst-study-settled")

  for (const timeline of await folded.all()) await timeline.click()
  await page.getByRole("button", { name: /The bundle solves/ }).click()
  await expect(page.getByText("waits for the run")).toBeVisible()
  const step = (title: string) =>
    page.locator('[data-slot="rail-step"]').filter({ hasText: title }).first()
  const shots = [
    ["scope", step("Scope"), "start"],
    ["bundle", step("Bundle"), "start"],
    ["end", step("Results"), "end"],
  ] as const
  for (const [name, target, block] of shots) {
    await captureAll(page, `asst-study-unfolded-${name}`, () => scrollTo(page, target, block))
  }
})

test("turn-cards", async ({ page }) => {
  const finished = randomUUID()
  const cancelled = randomUUID()
  const live = randomUUID()
  await stubDocuments(page)
  await stubRuns(page, { [finished]: "COMPLETED", [cancelled]: "CANCELLED", [live]: "RUNNING" })
  const chart = {
    type: "chart-ref",
    project_id: projectId,
    title: "Capacity by carrier",
    gist: "What is built",
    address: { surface: "network:results/networks/base.record", section: "results", item: "e1" },
  }
  await open(page, {
    messages: [
      user("Build the base case"),
      assistant([text("Done, the base case is in."), chart, turnCard(finished)]),
      user("Try a higher gas price"),
      assistant([
        text("Solving with a higher gas price."),
        turnCard(cancelled, {
          undone: {
            stopped_runs: [cancelled],
            kept_runs: [],
            kept_documents: [],
            deleted_documents: [REPORT_ID],
            // The user edited this file after the turn, so the undo left it.
            kept_files: ["scripts/solve.py"],
            study_steps: ["settle_spec", "write_bundle"],
            restored_files: 2,
          },
        }),
      ]),
      user("Now add offshore wind"),
      assistant([text("Offshore wind is added and solving."), chart, turnCard(live)]),
    ],
  })
  const cards = page.getByTestId("turn-card")
  await expect(cards).toHaveCount(3)
  const undo = cards.filter({ has: page.getByRole("button", { name: "Undo turn" }) })
  await expect(undo).toContainText("stops the run")
  const states = {
    older: cards.first(),
    undone: cards.filter({ hasText: "Turn undone" }),
    available: undo,
  }
  const shot = (stem: string, card: Locator) =>
    captureAll(page, `asst-turn-card-${stem}`, () =>
      // The thread may still be following its bottom, which pulls the card back out.
      expect(async () => {
        await scrollTo(page, card, "center")
        await page.waitForTimeout(200)
        await expect(card).toBeInViewport({ ratio: 1, timeout: 0 })
      }).toPass({ timeout: 10_000 }),
    )
  for (const [state, card] of Object.entries(states)) {
    await expect(card).toHaveCount(1)
    await shot(state, card)
  }
  await undo.getByRole("button", { name: /changed/ }).click()
  await expect(undo.getByText("scripts/solve.py")).toBeVisible()
  await shot("files", undo)
})

test("thread-parts", async ({ page }) => {
  await stubDocuments(page)
  const asked = [question("p1", "mode", "Which mode?", ["Dispatch", "Capacity"])]
  await open(page, {
    messages: [
      user("Show me everything you can do"),
      assistant([
        text("Here is **one of each** part."),
        tool("a", "list_networks"),
        tool("b", "describe_network", { path: "results/networks/base.record" }),
        tool("c", "mcp__search__web", { query: "congestion rent" }),
        { type: "run-ref", name: "Dispatch run", run_id: randomUUID() },
        {
          type: "document-ref",
          name: "Congestion report",
          document_id: randomUUID(),
          kind: "report",
          version: 1,
        },
        {
          type: "chart-ref",
          gist: "Congestion rent by country",
          project_id: projectId,
          address: { surface: `run:${randomUUID()}`, section: "compare", item: randomUUID() },
          title: "Congestion rent",
        },
        { type: "compaction" },
        { type: "ask", questions: asked },
      ]),
      {
        role: "user",
        parts: [
          {
            type: "answer",
            key: "mode",
            question_id: "p1",
            values: ["dispatch"],
            other: false,
          },
        ],
      },
      { role: "event", parts: [text("m.schlott renamed this chat")] },
      assistant([tool("d", "run_python", { code: "solve()" }, ""), text("Stopped here.")], {
        status: "cancelled",
        completed_at: secondsFromNow(12),
      }),
      assistant([tool("e", "run_shell", { command: "snakemake" }, ""), text("Cut off.")], {
        status: "interrupted",
      }),
      assistant([], {
        status: "error",
        failure: {
          kind: "refused",
          message: "The API key was rejected (401).",
          status: 401,
        },
      }),
      assistant([], {
        status: "error",
        failure: { kind: "budget", message: "Your monthly credit is used up." },
      }),
      assistant([text("Congestion rent falls on the German side by 31 MEUR/a.")], {
        tokens: { input: 18_400, output: 1_250 },
      }),
    ],
  })
  await expect(page.getByText("Congestion rent falls").first()).toBeVisible()
  await expect(page.getByLabel("Token usage").first()).toBeVisible()
  await captureAll(page, "asst-thread-parts")
  // The first reply's timeline, unfolded, is far above the bottom the thread rests at.
  const timeline = page.getByRole("button", { name: /^Worked/ }).first()
  await timeline.click()
  await captureAll(page, "asst-thread-parts-tools", () => scrollTo(page, timeline, "start"))
})
