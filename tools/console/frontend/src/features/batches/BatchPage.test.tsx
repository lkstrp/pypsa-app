/** Seam test for the batch page over the query harness. */
import { render, screen, within } from "@testing-library/react"
import { Route, Routes } from "react-router"
import { beforeEach, describe, expect, it } from "vitest"
import type { components } from "@/lib/api/schema"
import { stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { BatchPage } from "./BatchPage"

type View = components["schemas"]["BranchView"]

const node = (v: Partial<View> & Pick<View, "point" | "answer" | "state">): View => ({
  name: null,
  reason: null,
  error: null,
  status: null,
  passed: null,
  session_id: null,
  children: [],
  ...v,
})

const TREE: View = node({
  point: "trunk",
  answer: "",
  state: "leaf",
  children: [
    node({
      point: "ask:region",
      answer: "eu",
      state: "leaf",
      children: [
        node({
          point: "plan",
          answer: "confirm",
          state: "leaf",
          name: "b1-p+eu+confirm",
          status: "complete",
          passed: true,
          session_id: "s-1",
        }),
      ],
    }),
    node({ point: "ask:region", answer: "de", state: "infra", name: "b1-p+de", reason: "fork refused: turn in progress" }),
    node({ point: "ask:region", answer: "it", state: "leaf", name: "b1-p+it", status: "infra", error: "assistant went away" }),
    node({ point: "ask:region", answer: "fr", state: "cut", reason: "cut by the budget" }),
  ],
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/batches/b1/branches", [{ case_name: "p", trial_index: 0, tree: TREE }])
})

describe("BatchPage", () => {
  it("draws the tree with a badge, a session link and the reasons", async () => {
    const Wrapper = wrapper(testQueryClient(), ["/batches/b1"])
    render(
      <Wrapper>
        <Routes>
          <Route path="/batches/:batch" element={<BatchPage />} />
        </Routes>
      </Wrapper>,
    )
    const tree = await screen.findByRole("region", { name: "p trial 0" })
    expect(within(tree).getByText("ask:region = eu")).toBeInTheDocument()
    const leaf = within(tree).getByText("plan = confirm").parentElement!
    expect(within(leaf).getByText("pass")).toBeInTheDocument()
    expect(within(leaf).getByRole("link", { name: "session" })).toHaveAttribute("href", "/sessions/s-1")
    expect(within(tree).getByText("fork refused: turn in progress")).toBeInTheDocument()
    expect(within(tree).getByText("assistant went away")).toBeInTheDocument()
    expect(within(tree).getByText("cut by the budget")).toBeInTheDocument()
    expect(within(tree).getAllByText("infra")).toHaveLength(2)
  })
})
