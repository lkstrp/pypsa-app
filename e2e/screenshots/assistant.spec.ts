/**
 * Captures the `asst-*` board states into `frontend/screenshots/` via `make screenshots`.
 * Threads are stubbed by `stubAssistantSession`, and it is not part of `make test-e2e` or CI.
 */
import fs from "node:fs"
import path from "node:path"
import { randomUUID } from "node:crypto"
import { expect, test, type Page } from "@playwright/test"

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
const tool = (id: string, summary: string, name = "bash") => ({
  type: "tool-call",
  id,
  name,
  summary,
  args: {},
})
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
          tool("t1", "Read the network statistics", "read"),
          tool("t2", "Run the congestion query"),
        ],
        { status: "streaming" },
      ),
    ],
  })
  await expect(page.getByText("Tools used (2)").first()).toBeVisible()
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

test("thread-parts", async ({ page }) => {
  const now = new Date().toISOString()
  const layout = {
    type: "layout",
    layout: { type: "pane", active: 0, tabs: [] },
    adds: [],
    lines: ["Opened the report and the map", "Closed the network"],
  }
  const runId = randomUUID()
  const liveRunId = randomUUID()
  const undoneRunId = randomUUID()
  const reportId = randomUUID()
  // The stack has no such runs, so each card state gets its run's status from a stub.
  const runStub = (id: string, status: string) => ({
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
    monitored: false,
    keep: [],
    cost: { amount: 0, currency: "EUR", unpriced: [] },
    cancelled_for_budget: false,
    core_seconds: null,
    work: { up_to_date: false, jobs_computed: 0, cache_hits: 0 },
  })
  const runStatuses: Record<string, string> = {
    [runId]: "COMPLETED",
    [liveRunId]: "RUNNING",
    [undoneRunId]: "CANCELLED",
  }
  await page.route(/\/api\/v1\/runs\/[0-9a-f-]{36}\/?$/, (route) => {
    const id =
      route
        .request()
        .url()
        .match(/runs\/([0-9a-f-]{36})/)?.[1] ?? ""
    const status = runStatuses[id]
    return status
      ? route.fulfill({ json: runStub(id, status) })
      : route.fulfill({ status: 404, json: { detail: "Run not found" } })
  })
  const turnCard = {
    type: "change-card",
    live: false,
    undoable: true,
    from_tree: "a",
    to_tree: "b",
    opened: [{ slot: "main", count: 2 }],
    runs: [{ run_id: runId, name: "Dispatch run" }],
    documents: [
      { document_id: reportId, kind: "report", title: "Congestion report", action: "created" },
    ],
    study_steps: ["settle_spec", "settle_spec", "write_bundle"],
    files: [
      { path: "config.yaml", status: "M", additions: 3, deletions: 1 },
      { path: "scripts/solve.py", status: "A", additions: 24, deletions: 0 },
    ],
  }
  const asked = [question("p1", "mode", "Which mode?", ["Dispatch", "Capacity"])]
  await open(page, {
    study: {
      id: randomUUID(),
      stage: "pre-bundle",
      bundle: null,
      specs: {},
      review_current: false,
      review: {
        outcome: "reviewed",
        plain_summary: "The bundle solves, but one carrier cost looks off.",
        dry_run_ok: true,
        dry_run_tail: "",
        findings: [
          {
            severity: "blocking",
            target: "costs.gas.marginal_cost",
            problem: "The gas price is ten times the scenario's assumption.",
            evidence: "config.yaml sets 350 €/MWh, the scenario quotes 35.",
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
    },
    monitors: [
      {
        id: randomUUID(),
        kind: "run",
        name: "Dispatch run",
        run_status: null,
        settled_at: null,
        started_at: now,
        state: "armed",
        subject_id: randomUUID(),
      },
    ],
    messages: [
      user("Show me everything you can do"),
      assistant([
        text("Here is **one of each** part."),
        tool("a", "Listed the files", "ls"),
        tool("b", "Read the network", "read"),
        tool("c", "Ran the query"),
        layout,
        { type: "run-ref", name: "Dispatch run", run_id: randomUUID() },
        {
          type: "document-ref",
          name: "Congestion report",
          document_id: randomUUID(),
          kind: "report",
        },
        {
          type: "clone-ref",
          error: null,
          finished_at: now,
          name: "Base workflow",
          project_id: projectId,
          started_at: now,
          status: "finished",
        },
        {
          type: "chart-ref",
          gist: "Congestion rent by country",
          project_id: projectId,
          address: { surface: `run:${randomUUID()}`, section: "compare", item: randomUUID() },
          title: "Congestion rent",
        },
        // The turn card as it grows: live, final (an older turn, so no undo), and undone,
        // each with every row kind.
        {
          ...turnCard,
          live: true,
          runs: [{ run_id: liveRunId, name: "Dispatch run" }],
        },
        turnCard,
        {
          ...turnCard,
          runs: [{ run_id: undoneRunId, name: "Dispatch run" }],
          undone: {
            stopped_runs: [undoneRunId],
            kept_runs: [],
            kept_documents: [],
            deleted_documents: [reportId],
            // The user edited this file after the turn, so the undo left it.
            kept_files: ["scripts/solve.py"],
            study_steps: [],
            restored_files: 1,
          },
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
      assistant([text("Stopped here.")], { status: "cancelled" }),
      assistant([text("Cut off.")], { status: "interrupted" }),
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
      // The latest settled turn, so its card carries "Undo turn".
      assistant([text("Congestion rent falls on the German side by 31 M€/a."), turnCard], {
        tokens: { input: 18_400, output: 1_250 },
      }),
    ],
  })
  await expect(page.getByText("Congestion rent falls").first()).toBeVisible()
  await expect(page.getByText("The bundle solves").first()).toBeVisible()
  await expect(page.getByLabel("Token usage").first()).toBeVisible()
  // The board shows the tools group expanded.
  await page
    .getByRole("button", { name: /Tools used \(3\)/ })
    .first()
    .click()
  await captureAll(page, "asst-thread-parts")
  // The thread rests at its bottom, so each card state is scrolled to the middle of the
  // chat before its shot.
  const cards = page.getByTestId("change-card")
  const states = {
    final: cards.filter({ hasText: "Undo turn" }),
    live: cards.filter({ hasText: "This turn so far" }),
    undone: cards.filter({ hasText: "Turn undone" }),
    older: cards.filter({ hasText: "This turn changed" }).filter({ hasNotText: "Undo turn" }),
  }
  for (const [state, card] of Object.entries(states)) {
    await expect(card).toHaveCount(1)
    await captureAll(page, `asst-turn-card-${state}`, async () => {
      await card.evaluate((el) => el.scrollIntoView({ block: "center" }))
      await expect(card).toBeInViewport({ ratio: 1 })
      // Off the card, so no row shows a hover underline.
      await page.mouse.move(0, 0)
    })
  }
})
