import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness";
import type { BatchDetail, BatchSummary, TrialView } from "@/lib/api/client";
import { keys } from "@/lib/api/queries";
import { BatchPage } from "./BatchPage";
import { CasePanel } from "./CasePanel";

let http: FetchStub;

beforeEach(() => {
  http = stubFetch();
});

const SPEND = {
  tokens: { input: 1000, output: 500, cache_read: 200, cache_write: 0 },
  cost_eur: 1.5,
  cache: { input_tokens: 1000, cache_read_tokens: 200, cache_hit_rate: 0.2, cost_per_turn: 0.1 },
} as unknown as NonNullable<BatchDetail["numbers"]>["spend"];

const BATCH: BatchDetail = {
  batch: "b1",
  schedule_id: 3,
  state: "finished",
  reason: null,
  exit_code: 0,
  stderr_tail: null,
  aa: false,
  queued_at: "2026-03-01T09:00:00Z",
  started_at: "2026-03-01T10:00:00Z",
  finished_at: "2026-03-01T11:00:00Z",
  manifest: null,
  trigger: "schedule",
  schedule_name: "nightly",
  app_commit: "abcdef1234567890",
  models: { assistant: "claude-x" },
  numbers: {
    tiers: [
      {
        tier: "smoke",
        trials: 10,
        counted: 7,
        passed: 8,
        pass_rate: 0.8,
        interval: [0.55, 0.93],
        pass_k: 0.6,
        pass_k_cases: 5,
        uncounted: { "sim-error": 2, infra: 1 },
      },
    ],
    gate: { inert: false, passing: 4, cases: 5, failed: true, short: ["case-b"] },
    aa: null,
    spend: SPEND,
  },
  change: { against: "b0", tiers: [], recovered: 1, now_failing: 1 },
  progress: null,
  flips: [
    {
      case_name: "case-a",
      tier: "smoke",
      change: "now_failing",
      before_passed: 3,
      before_counted: 3,
      after_passed: 1,
      after_counted: 3,
    },
    {
      case_name: "case-b",
      tier: "smoke",
      change: "recovered",
      before_passed: 0,
      before_counted: 3,
      after_passed: 3,
      after_counted: 3,
    },
  ],
};

const TRIAL = (over: Partial<TrialView>): TrialView =>
  ({
    interview: "i",
    case_name: "case-a",
    kind: "study",
    tier: "smoke",
    trial_index: 0,
    status: "complete",
    passed: true,
    reused: false,
    session_id: "sess 1",
    expectations: [],
    turns: 1,
    cost_eur: 0.1,
    ...over,
  }) as TrialView;

const TRIALS = [
  TRIAL({}),
  TRIAL({ trial_index: 1, passed: false, session_id: null }),
  TRIAL({ case_name: "case-b", passed: null, status: "infra", session_id: null }),
];

function renderPage(path = "/evals/batches/b1", client = testQueryClient()) {
  const Wrapper = wrapper(client, [path]);
  render(
    <Wrapper>
      <Routes>
        <Route path="/evals/batches/:batch" element={<BatchPage />}>
          <Route path="cases/:caseKey" element={<CasePanel />} />
        </Route>
        <Route path="/evals/batches" element={<p>batches page</p>} />
      </Routes>
    </Wrapper>,
  );
}

function routes(batch: BatchDetail = BATCH, trials: TrialView[] = TRIALS) {
  http.route("/api/batches/b1", batch);
  http.route("/api/batches/b1/trials", trials);
  http.route("/api/batches", [
    { ...BATCH, batch: "b1" },
    { ...BATCH, batch: "b0" },
  ] as BatchSummary[]);
}

describe("BatchPage", () => {
  it("shows a loading state", async () => {
    routes();
    renderPage();
    expect(screen.getByRole("status")).toBeInTheDocument();
    await screen.findByRole("heading", { name: /b1/ });
  });

  it("shows the error state", async () => {
    http.route("/api/batches/b1", { detail: "boom" }, 500);
    http.route("/api/batches/b1/trials", []);
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
  });

  it("keeps the loaded header and grid when a poll fails", async () => {
    routes({ ...BATCH, state: "running", progress: { recorded: 2, planned: 6 } });
    const client = testQueryClient();
    renderPage(undefined, client);
    await screen.findByRole("link", { name: /case-a trial 1/ });
    http.route("/api/batches/b1", { detail: "boom" }, 500);
    http.route("/api/batches/b1/trials", { detail: "boom" }, 500);
    await refetchAll(client);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: /b1/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /case-a trial 1/ })).toBeInTheDocument();
  });

  it("renders NotFound for a 404", async () => {
    http.route("/api/batches/b1", { detail: "no such batch" }, 404);
    http.route("/api/batches/b1/trials", { detail: "no such batch" }, 404);
    renderPage();
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(screen.getAllByRole("banner")).toHaveLength(1);
  });

  it("renders one NotFound without a request for a bad batch id", async () => {
    renderPage("/evals/batches/a%2Fb");
    expect(await screen.findByText("Page not found")).toBeInTheDocument();
    expect(screen.getAllByRole("banner")).toHaveLength(1);
    expect(http.requests).toHaveLength(0);
  });

  it("shows the empty grid message", async () => {
    routes(BATCH, []);
    renderPage();
    expect(await screen.findByText(/no trials/i)).toBeInTheDocument();
  });

  it("shows the header pins and the gate verdict", async () => {
    routes();
    renderPage();
    const head = await screen.findByTestId("batch-header");
    expect(
      within(head).getByText("Finished", { selector: "[data-slot=badge]" }),
    ).toBeInTheDocument();
    expect(within(head).getByText("abcdef1")).toBeInTheDocument();
    expect(within(head).getByText(/claude-x/)).toBeInTheDocument();
    expect(within(head).getByText(/nightly/)).toBeInTheDocument();
    expect(within(head).getByText(/failed/i)).toBeInTheDocument();
    expect(within(head).getByText(/case-b/)).toBeInTheDocument();
  });

  it("shows the four number cards", async () => {
    routes();
    renderPage();
    expect(await screen.findByText("80%")).toBeInTheDocument();
    expect(screen.getByText(/55.*93%/)).toBeInTheDocument();
    expect(screen.getByText("60%")).toBeInTheDocument();
    expect(screen.getByText(/5 cases/)).toBeInTheDocument();
    expect(screen.getByText("sim-error")).toBeInTheDocument();
    expect(screen.getByText("€1.50")).toBeInTheDocument();
  });

  it("lists the flips with their before and after", async () => {
    routes();
    renderPage();
    const section = await screen.findByTestId("flips");
    expect(within(section).getByRole("link", { name: "case-a" })).toHaveAttribute(
      "href",
      "/evals/batches/b1/cases/case-a",
    );
    expect(within(section).getByText("3/3 → 1/3")).toBeInTheDocument();
    expect(within(section).getByText("0/3 → 3/3")).toBeInTheDocument();
  });

  it("says nothing flipped, and hides the section without a previous batch", async () => {
    routes({ ...BATCH, flips: [] });
    renderPage();
    expect(await screen.findByText(/nothing flipped/i)).toBeInTheDocument();
  });

  it("hides the flips when there is no previous batch", async () => {
    routes({ ...BATCH, change: null, flips: [] });
    renderPage();
    await screen.findByTestId("batch-header");
    expect(screen.queryByTestId("flips")).not.toBeInTheDocument();
  });

  it("links a square to its session and leaves one without a session inert", async () => {
    routes();
    renderPage();
    const link = await screen.findByRole("link", { name: /case-a trial 1/ });
    expect(link).toHaveAttribute("href", "/sessions/sess%201");
    for (const inert of screen.getAllByTitle(/no session/i)) expect(inert.tagName).not.toBe("A");
    expect(screen.getByText(/reused/i)).toBeInTheDocument();
  });

  it("heads the grid with the trial numbers the squares are labelled with", async () => {
    routes();
    renderPage();
    await screen.findByRole("link", { name: /case-a trial 1/ });
    const head = screen.getByText("Case").parentElement!;
    expect(head).toHaveTextContent("Case12");
    expect(screen.getByRole("img", { name: /case-a trial 2/ })).toBeInTheDocument();
  });

  it("gives a single trial at index 0 one header column with its square under it", async () => {
    routes(BATCH, [TRIAL({})]);
    renderPage();
    const square = await screen.findByRole("link", { name: /case-a trial 1/ });
    const head = screen.getByText("Case").parentElement!;
    expect(head).toHaveTextContent(/^Case1$/);
    const cells = square.parentElement!.children;
    expect(cells).toHaveLength(1);
    expect(cells[0]).toBe(square);
  });

  it("makes one column per trial index present, whatever the index", async () => {
    routes(BATCH, [TRIAL({ trial_index: 1 })]);
    renderPage();
    const square = await screen.findByRole("link", { name: /case-a trial 2/ });
    expect(screen.getByText("Case").parentElement!).toHaveTextContent(/^Case2$/);
    expect(square.parentElement!.children).toHaveLength(1);
  });

  it("shows an ungraded recorded trial as not counted, and an unrecorded one as pending, while the batch runs", async () => {
    routes({ ...BATCH, state: "running", progress: { recorded: 2, planned: 4 } }, [
      TRIAL({ passed: null, status: "complete" }),
      TRIAL({ case_name: "case-b", trial_index: 1 }),
    ]);
    renderPage();
    const ungraded = await screen.findByRole("link", { name: /case-a trial 1/ });
    expect(ungraded.className).toContain("bg-muted-foreground/40");
    const pending = screen.getByRole("img", { name: /case-a trial 2: pending/ });
    expect(pending.className).toContain("border-dashed");
  });

  it("fetches the trials once more when the batch finishes", async () => {
    const running = [TRIAL({}), TRIAL({ case_name: "case-b", trial_index: 1 })];
    routes({ ...BATCH, state: "running", progress: { recorded: 2, planned: 4 } }, running);
    const client = testQueryClient();
    renderPage(undefined, client);
    await screen.findByRole("img", { name: /case-a trial 2: pending/ });
    routes(BATCH, [...running, TRIAL({ trial_index: 1, passed: true })]);
    await act(() => client.refetchQueries({ queryKey: keys.batch("b1"), exact: true }));
    expect(await screen.findByRole("link", { name: /case-a trial 2/ })).toBeInTheDocument();
  });

  it("leaves an unrecorded cell blank once the batch has finished", async () => {
    routes(BATCH, [TRIAL({}), TRIAL({ case_name: "case-b", trial_index: 1 })]);
    renderPage();
    await screen.findByRole("link", { name: /case-a trial 1/ });
    expect(screen.queryByRole("img", { name: /pending/ })).not.toBeInTheDocument();
  });

  it("highlights the open case's row in the grid", async () => {
    routes();
    http.route("/api/cases/case-b", {
      key: "case-b",
      name: "Case B",
      history: [],
      expect: {},
      must_not: [],
    } as never);
    renderPage("/evals/batches/b1/cases/case-b");
    await screen.findByRole("link", { name: /case-a trial 1/ });
    const rows = document.querySelectorAll("li[aria-current]");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("case-b");
  });

  it("hides the grid below md while a case is open and shows the panel full width", async () => {
    routes();
    http.route("/api/cases/case-a", {
      key: "case-a",
      name: "Case A",
      history: [],
      expect: {},
      must_not: [],
    } as never);
    renderPage("/evals/batches/b1/cases/case-a");
    const aside = await screen.findByRole("complementary", { name: "Case" });
    expect(aside.className).toContain("w-full");
    expect(aside.className).toContain("md:w-96");
    expect(document.querySelector("main")!.className).toContain("hidden md:block");
  });

  it("requests the comparison with against and clears it", async () => {
    routes();
    http.route("/api/batches/b1/compare", {
      base: "b0",
      head: "b1",
      tiers: [{ tier: "smoke", before: 0.7, after: 0.8, diff: 0.1 }],
      flips: [],
    });
    renderPage();
    await screen.findByTestId("batch-header");
    await userEvent.selectOptions(await screen.findByLabelText(/compare/i), "b0");
    expect(await screen.findByText("+10 pts")).toBeInTheDocument();
    const req = http.requests.find((r) => r.path === "/api/batches/b1/compare")!;
    expect(new URL(req.url).searchParams.get("against")).toBe("b0");
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByText("+10 pts")).not.toBeInTheDocument();
  });

  it("keeps the ?against= comparison on case and flip links", async () => {
    routes();
    http.route("/api/batches/b1/compare", { base: "b0", head: "b1", tiers: [], flips: [] });
    renderPage("/evals/batches/b1?against=b0");
    const section = await screen.findByTestId("flips");
    expect(within(section).getByRole("link", { name: "case-a" })).toHaveAttribute(
      "href",
      "/evals/batches/b1/cases/case-a?against=b0",
    );
    const gridLinks = screen.getAllByRole("link", { name: "case-a" }).filter((l) => !section.contains(l));
    expect(gridLinks[0]).toHaveAttribute("href", "/evals/batches/b1/cases/case-a?against=b0");
  });

  it("runs again and navigates to the new batch", async () => {
    routes();
    http.route("/api/schedules/3/run", { ...BATCH, batch: "new1", state: "queued" });
    http.route("/api/batches/new1", { ...BATCH, batch: "new1" });
    http.route("/api/batches/new1/trials", []);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Run again" }));
    expect(await screen.findByRole("heading", { name: /new1/ })).toBeInTheDocument();
    expect(http.requests.find((r) => r.method === "POST")?.path).toBe("/api/schedules/3/run");
  });

  it("hides run again without a schedule", async () => {
    routes({ ...BATCH, schedule_id: null });
    renderPage();
    await screen.findByTestId("batch-header");
    expect(screen.queryByRole("button", { name: "Run again" })).not.toBeInTheDocument();
  });

  it("cancels a running batch and shows a 409 inline", async () => {
    routes({ ...BATCH, state: "running", progress: { recorded: 2, planned: 6 } });
    http.route("/api/batches/b1/cancel", { detail: "already finished" }, 409);
    renderPage();
    expect(await screen.findByRole("progressbar")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === "/api/batches/b1/cancel")).toBe(true),
    );
    expect(http.requests.find((r) => r.path === "/api/batches/b1/cancel")?.method).toBe("POST");
    expect(await screen.findByText("already finished")).toBeInTheDocument();
  });

  it("hides cancel for a finished batch", async () => {
    routes();
    renderPage();
    await screen.findByTestId("batch-header");
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
  });

  it("keeps one top bar with an invalid case key and keeps the grid", async () => {
    routes();
    renderPage("/evals/batches/b1/cases/a%2Fb");
    expect(await screen.findByText(/case not found/i)).toBeInTheDocument();
    expect(screen.getAllByRole("banner")).toHaveLength(1);
    expect(await screen.findByRole("link", { name: /case-a trial 1/ })).toBeInTheDocument();
  });
});
