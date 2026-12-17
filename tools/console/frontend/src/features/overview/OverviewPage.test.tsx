import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness";
import type { BatchDetail, BatchSummary, Flip, Overview } from "@/lib/api/client";
import { OverviewPage } from "./OverviewPage";

let http: FetchStub;

beforeEach(() => {
  http = stubFetch();
});

const SPEND = {
  tokens: { input: 0, output: 0, cache_read: 0, cache_write: 0 },
  sim_tokens: { input: 0, output: 0, cache_read: 0, cache_write: 0 },
  judge_tokens: { input: 0, output: 0, cache_read: 0, cache_write: 0 },
  cost_eur: 1.5,
  unpriced: [],
  turns: 10,
  cache: { hits: 0, misses: 0 },
} as unknown as NonNullable<BatchSummary["numbers"]>["spend"];

const SUMMARY: BatchSummary = {
  batch: "b1",
  schedule_id: 1,
  state: "finished",
  reason: null,
  exit_code: 0,
  stderr_tail: null,
  aa: false,
  queued_at: null,
  started_at: "2026-03-01T10:00:00Z",
  finished_at: "2026-03-01T11:00:00Z",
  manifest: null,
  trigger: "schedule",
  schedule_name: "nightly",
  app_commit: "abcdef1234567890",
  models: {},
  numbers: {
    tiers: [
      {
        tier: "smoke",
        trials: 10,
        counted: 10,
        passed: 8,
        pass_rate: 0.8,
        interval: [0.55, 0.93],
        pass_k: 0.6,
        pass_k_cases: 5,
        uncounted: {},
      },
    ],
    gate: { inert: false, passing: 4, cases: 5, failed: false },
    aa: null,
    spend: SPEND,
  },
  change: {
    against: "b0",
    tiers: [{ tier: "smoke", before: 0.7, after: 0.8, diff: 0.1 }],
    recovered: 1,
    now_failing: 0,
  },
  progress: null,
};

const flip = (n: number, change: Flip["change"]): Flip => ({
  case_name: `case-${n}`,
  tier: "smoke",
  change,
  before_passed: 0,
  before_counted: 1,
  after_passed: 1,
  after_counted: 1,
});

const DETAIL: BatchDetail = {
  ...SUMMARY,
  started_at: SUMMARY.started_at,
  flips: [flip(1, "recovered"), flip(2, "now_failing")],
} as BatchDetail;

const EMPTY: Overview = {
  tiers: [],
  active: [],
  new_reports: 0,
  unlabelled_reviews: null,
  sources: [],
};

function renderPage(client = testQueryClient()) {
  const Wrapper = wrapper(client, ["/"]);
  render(
    <Wrapper>
      <OverviewPage />
    </Wrapper>,
  );
}

describe("OverviewPage", () => {
  it("shows a loading state until the overview arrives", async () => {
    http.route("/api/overview", EMPTY);
    renderPage();
    expect(screen.getByRole("status")).toBeInTheDocument();
    await screen.findByText(/no tiers/i);
  });

  it("shows an empty message for no tiers, no sources and no running batch", async () => {
    http.route("/api/overview", EMPTY);
    renderPage();
    expect(await screen.findByText(/no tiers/i)).toBeInTheDocument();
    expect(screen.getByText(/no sources/i)).toBeInTheDocument();
    expect(screen.getByText(/no batch is running/i)).toBeInTheDocument();
  });

  it("keeps the loaded overview when a poll fails", async () => {
    http.route("/api/overview", EMPTY);
    const client = testQueryClient();
    renderPage(client);
    await screen.findByText(/no tiers/i);
    http.route("/api/overview", { detail: "boom" }, 500);
    await refetchAll(client);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText(/no tiers/i)).toBeInTheDocument();
  });

  it("shows the error state and retries", async () => {
    http.route("/api/overview", { detail: "boom" }, 500);
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === "/api/overview")).toHaveLength(2),
    );
  });

  it("renders a tier tile with its numbers and a link to the batch", async () => {
    http.route("/api/overview", { ...EMPTY, tiers: [{ tier: "smoke", batch: SUMMARY }] });
    http.route("/api/batches/b1", DETAIL);
    renderPage();
    const tile = await screen.findByTestId("tier-smoke");
    expect(within(tile).getByText("smoke")).toBeInTheDocument();
    expect(within(tile).getByText("Gate passed")).toBeInTheDocument();
    expect(within(tile).getByText("80%")).toBeInTheDocument();
    expect(within(tile).getByText(/55.*93%/)).toBeInTheDocument();
    expect(within(tile).getByText("+10 pts")).toBeInTheDocument();
    expect(within(tile).getByText("60%")).toBeInTheDocument();
    expect(within(tile).getByText("2026-03-01 11:00:00")).toBeInTheDocument();
    expect(within(tile).getByText("abcdef1")).toBeInTheDocument();
    expect(within(tile).getByText("€1.50")).toBeInTheDocument();
    expect(within(tile).getByRole("link", { name: /batch b1/i })).toHaveAttribute(
      "href",
      "/evals/batches/b1",
    );
  });

  it("labels an inert gate like the batch page", async () => {
    const inert = {
      ...SUMMARY,
      numbers: { ...SUMMARY.numbers!, gate: { inert: true, passing: 0, cases: 0, failed: false } },
    };
    http.route("/api/overview", { ...EMPTY, tiers: [{ tier: "smoke", batch: inert }] });
    http.route("/api/batches/b1", DETAIL);
    renderPage();
    const tile = await screen.findByTestId("tier-smoke");
    expect(within(tile).getByText("Gate inert")).toBeInTheDocument();
  });

  it("fetches the batch detail for flips and caps them at five", async () => {
    http.route("/api/overview", { ...EMPTY, tiers: [{ tier: "smoke", batch: SUMMARY }] });
    http.route("/api/batches/b1", {
      ...DETAIL,
      flips: [1, 2, 3, 4, 5, 6, 7].map((n) => flip(n, n === 2 ? "now_failing" : "recovered")),
    });
    renderPage();
    const tile = await screen.findByTestId("tier-smoke");
    expect(await within(tile).findByText("case-1")).toBeInTheDocument();
    expect(http.requests.some((r) => r.method === "GET" && r.path === "/api/batches/b1")).toBe(
      true,
    );
    expect(within(tile).getByText("case-5")).toBeInTheDocument();
    expect(within(tile).queryByText("case-6")).not.toBeInTheDocument();
    expect(within(tile).getByText("+2 more")).toBeInTheDocument();
    expect(within(tile).getByText(/now failing/i)).toBeInTheDocument();
  });

  it("lists only the tile's own tier flips when one batch is the tile for both tiers", async () => {
    http.route("/api/overview", {
      ...EMPTY,
      tiers: [
        { tier: "smoke", batch: SUMMARY },
        { tier: "capability", batch: SUMMARY },
      ],
    });
    http.route("/api/batches/b1", {
      ...DETAIL,
      flips: [flip(1, "recovered"), { ...flip(2, "now_failing"), tier: "capability" }],
    });
    renderPage();
    const smoke = await screen.findByTestId("tier-smoke");
    const capability = await screen.findByTestId("tier-capability");
    expect(await within(smoke).findByText("case-1")).toBeInTheDocument();
    expect(await within(capability).findByText("case-2")).toBeInTheDocument();
    expect(within(smoke).queryByText("case-2")).not.toBeInTheDocument();
    expect(within(smoke).queryByText(/now failing/i)).not.toBeInTheDocument();
    expect(within(capability).queryByText("case-1")).not.toBeInTheDocument();
  });

  it("shows the running batch with progress and a link", async () => {
    const running: BatchSummary = {
      ...SUMMARY,
      batch: "b2",
      state: "running",
      schedule_name: "hourly",
      progress: { recorded: 3, planned: 12 },
    };
    http.route("/api/overview", { ...EMPTY, active: [running] });
    renderPage();
    const row = await screen.findByTestId("active-b2");
    expect(within(row).getByText("hourly")).toBeInTheDocument();
    expect(within(row).getByText("Running")).toBeInTheDocument();
    const bar = within(row).getByRole("progressbar") as HTMLProgressElement;
    expect([bar.value, bar.max]).toEqual([3, 12]);
    expect(within(row).getByRole("link")).toHaveAttribute("href", "/evals/batches/b2");
  });

  it("shows a count when the plan is unknown", async () => {
    const running: BatchSummary = {
      ...SUMMARY,
      batch: "b2",
      state: "queued",
      progress: { recorded: 4, planned: null },
    };
    http.route("/api/overview", { ...EMPTY, active: [running] });
    renderPage();
    const row = await screen.findByTestId("active-b2");
    expect(within(row).getByText("4 recorded")).toBeInTheDocument();
    expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("shows the review placeholder, new reports and receiver health", async () => {
    const old = new Date(Date.now() - 30 * 3600_000).toISOString();
    const fresh = new Date(Date.now() - 5 * 60_000).toISOString();
    http.route("/api/overview", {
      ...EMPTY,
      new_reports: 3,
      sources: [
        { source: "alpha", last_span_at: fresh },
        { source: "beta", last_span_at: old },
      ],
    });
    renderPage();
    expect(await screen.findByText(/arrives with sessions/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Sessions" })).toHaveAttribute(
      "href",
      "/sessions",
    );
    expect(screen.getByRole("link", { name: /3 new reports/i })).toHaveAttribute("href", "/inbox");
    const alpha = screen.getByTestId("source-alpha");
    expect(within(alpha).getByText("5 min ago")).toBeInTheDocument();
    expect(within(alpha).queryByText("silent")).not.toBeInTheDocument();
    const beta = screen.getByTestId("source-beta");
    expect(within(beta).getByText("silent")).toBeInTheDocument();
  });

  it("shows the unlabelled review count when present", async () => {
    http.route("/api/overview", { ...EMPTY, unlabelled_reviews: 7 });
    renderPage();
    expect(await screen.findByText("7")).toBeInTheDocument();
    expect(screen.queryByText(/arrives with sessions/i)).not.toBeInTheDocument();
  });
});
