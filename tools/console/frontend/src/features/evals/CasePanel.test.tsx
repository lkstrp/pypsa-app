import { render, screen, within } from "@testing-library/react";
import { Outlet, Route, Routes } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness";
import type { BranchView, CaseView, TrialView } from "@/lib/api/client";
import { CasePanel } from "./CasePanel";

let http: FetchStub;

beforeEach(() => {
  http = stubFetch();
});

const CASE: CaseView = {
  key: "case-a",
  name: "Case A",
  kind: "study",
  tier: "smoke",
  opener: "Let us study wind.",
  expect: { stage: "results", report: true },
  must_not: ["invent data"],
  history: [
    { batch: "b1", recorded_at: "2026-03-02T10:00:00Z", passed: 2, counted: 3 },
    { batch: "b0", recorded_at: "2026-03-01T10:00:00Z", passed: 3, counted: 3 },
  ],
  tree: null,
};

const TRIALS = [
  {
    interview: "i",
    case_name: "case-a",
    kind: "study",
    tier: "smoke",
    trial_index: 0,
    status: "complete",
    passed: false,
    reused: false,
    session_id: "s1",
    expectations: [
      {
        name: "stage",
        expected: "results",
        observed: "scoping",
        result: "fail",
        reason: "stopped early",
      },
    ],
    turns: 2,
    cost_eur: 0.1,
  },
  { ...({} as TrialView), case_name: "other", trial_index: 0, expectations: [] },
] as TrialView[];

function renderPanel(path = "/evals/batches/b1/cases/case-a") {
  const Wrapper = wrapper(testQueryClient(), [path]);
  render(
    <Wrapper>
      <Routes>
        <Route path="/evals/batches/:batch" element={<Outlet />}>
          <Route path="cases/:caseKey" element={<CasePanel />} />
        </Route>
      </Routes>
    </Wrapper>,
  );
}

function routes(detail: CaseView = CASE) {
  http.route("/api/cases/case-a", detail);
  http.route("/api/batches/b1/trials", TRIALS);
}

describe("CasePanel", () => {
  it("labels the trial like the grid", async () => {
    const dup = {
      ...TRIALS[0],
      expectations: [
        {
          name: "stage",
          expected: "results",
          observed: "intake",
          result: "fail",
          reason: "expected results, observed intake",
        },
      ],
    };
    http.route("/api/cases/case-a", CASE);
    http.route("/api/batches/b1/trials", [dup]);
    renderPanel();
    await screen.findByText("Case A");
    expect(screen.getByText(/^Trial 1/)).toBeInTheDocument();
    expect(screen.getByText(/expected results, observed intake/)).toBeInTheDocument();
  });

  it("shows a loading state", async () => {
    routes();
    renderPanel();
    expect(screen.getByRole("status")).toBeInTheDocument();
    await screen.findByText("Case A");
  });

  it("shows the error state", async () => {
    http.route("/api/cases/case-a", { detail: "boom" }, 500);
    http.route("/api/batches/b1/trials", []);
    renderPanel();
    expect(await screen.findByRole("alert")).toHaveTextContent("boom");
  });

  it("shows case not found inside the panel for a 404", async () => {
    http.route("/api/cases/case-a", { detail: "no such case" }, 404);
    http.route("/api/batches/b1/trials", []);
    renderPanel();
    expect(await screen.findByText(/case not found/i)).toBeInTheDocument();
    expect(screen.queryByRole("banner")).toBeNull();
  });

  it("requests the case with its key encoded", async () => {
    http.route("/api/cases/case%3Aa", CASE);
    http.route("/api/batches/b1/trials", TRIALS);
    renderPanel("/evals/batches/b1/cases/case:a");
    await screen.findByText("Case A");
    expect(http.requests.map((r) => r.path)).toContain("/api/cases/case%3Aa");
  });

  it("renders no request for a bad key", async () => {
    renderPanel("/evals/batches/b1/cases/a%2Fb");
    expect(await screen.findByText(/case not found/i)).toBeInTheDocument();
    expect(http.requests.filter((r) => r.path.startsWith("/api/cases"))).toHaveLength(0);
  });

  it("shows the persona, expectations and this batch's trials", async () => {
    routes();
    renderPanel();
    await screen.findByText("Case A");
    expect(screen.getByText("Let us study wind.")).toBeInTheDocument();
    expect(screen.getByText("smoke")).toBeInTheDocument();
    expect(screen.getByText(/invent data/)).toBeInTheDocument();
    expect(screen.getAllByText(/trial 1/i)).toHaveLength(1);
  });

  it("keeps a history date on one line", async () => {
    routes();
    renderPanel();
    await screen.findByText("Case A");
    const row = screen.getByRole("link", { name: "b1" }).closest("li")!;
    expect(row.querySelector(".whitespace-nowrap")).not.toBeNull();
  });

  it("lists history newest first with links to the batch and the current one marked", async () => {
    routes();
    renderPanel();
    await screen.findByText("Case A");
    const links = screen.getAllByRole("link", { name: /^b[01]$/ });
    expect(links.map((l) => l.textContent)).toEqual(["b1", "b0"]);
    expect(links[1]).toHaveAttribute("href", "/evals/batches/b0");
    expect(links[0].closest("li")).toHaveAttribute("aria-current", "true");
    expect(within(links[0].closest("li")!).getByText("2/3")).toBeInTheDocument();
  });

  it("keeps the API's history order when a reuse batch carries an older recorded_at", async () => {
    routes({
      ...CASE,
      history: [
        { batch: "b2", recorded_at: "2026-03-01T10:00:00Z", passed: 3, counted: 3 },
        { batch: "b1", recorded_at: "2026-03-02T10:00:00Z", passed: 2, counted: 3 },
      ],
    });
    renderPanel();
    await screen.findByText("Case A");
    const links = screen.getAllByRole("link", { name: /^b[12]$/ });
    expect(links.map((l) => l.textContent)).toEqual(["b2", "b1"]);
  });

  it("keeps the ?against= comparison on the close link", async () => {
    routes();
    renderPanel("/evals/batches/b1/cases/case-a?against=b0");
    expect(await screen.findByRole("link", { name: "Close case panel" })).toHaveAttribute(
      "href",
      "/evals/batches/b1?against=b0",
    );
  });

  it("shows empty history and tree", async () => {
    routes({ ...CASE, history: [], tree: null });
    renderPanel();
    await screen.findByText("Case A");
    expect(screen.getByText(/no history/i)).toBeInTheDocument();
    expect(screen.getByText(/no branch tree/i)).toBeInTheDocument();
  });

  it("renders the branch tree, session links and the source batch note", async () => {
    const tree: BranchView = {
      point: "root",
      answer: "start",
      state: "leaf",
      passed: true,
      session_id: "sess 1",
      children: [{ point: "p2", answer: "no", state: "cut", reason: "answer ends the interview", children: [] }],
    };
    routes({
      ...CASE,
      tree: { batch: "b0", trees: [{ case_name: "case-a", trial_index: 0, tree }] },
    });
    renderPanel();
    await screen.findByText("Case A");
    expect(screen.getByText(/this tree comes from batch/i).textContent).toMatch(/batch b0\./);
    expect(screen.getByText("p2")).toBeInTheDocument();
    expect(screen.getByText("cut")).toBeInTheDocument();
    expect(screen.getByText("answer ends the interview")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /session/i })).toHaveAttribute(
      "href",
      "/sessions/sess%201",
    );
  });

  it("asks for the persona key when the case is a branched leaf", async () => {
    routes();
    renderPanel("/evals/batches/b1/cases/case-a+yes+short");
    await screen.findByText("Case A");
    expect(http.requests.map((r) => r.path)).toContain("/api/cases/case-a");
  });
});
