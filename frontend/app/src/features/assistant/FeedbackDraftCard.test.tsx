/** The assistant's feedback draft card: preview, one-click Send through the relay, and the sent state. */
import { cleanup, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { FeedbackDraftPart, FeedbackReport } from "@/lib/api/types"
import { recordApiFailure, recordRoute, resetEvidenceForTests } from "@/lib/evidence"
import { useDialogStore } from "@/lib/stores/dialogs"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { resetSentDraftsForTests } from "@/features/feedback/sent-drafts"
import { FeedbackDraftCard } from "./FeedbackDraftCard"

const PART: FeedbackDraftPart = {
  type: "feedback-draft",
  id: "draft-card-1",
  kind: "bug",
  comment: "The run failed with a solver error after I changed the network.",
  context: {
    message_id: "99999999-2222-4333-8444-555555555555",
    tool_calls: [{ name: "run_model", args: "{}", error: "solver exploded" }],
  },
}

let http: FetchStub
let part: FeedbackDraftPart
let n = 0

function renderCard() {
  return renderApp(<FeedbackDraftCard part={part} />, {
    stub: http,
    route: "/projects/p1/networks/n1",
    auth: {
      version: { version: "1", pypsa_version: "1", mode: "server", feedback_enabled: true },
    },
  })
}

async function posted() {
  await vi.waitFor(() => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true))
  return apiRequests(http).find((r) => r.method === "POST")?.body as FeedbackReport
}

beforeEach(() => {
  // The sent store is module state, so each test gets its own draft id.
  part = { ...PART, id: `draft-card-${++n}` }
  http = stubFetch()
  http.route("/api/v1/feedback", null, 204)
  localStorage.clear()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  resetEvidenceForTests()
  useDialogStore.setState({ open: null })
})

describe("FeedbackDraftCard", () => {
  it("shows the kind, the clamped comment and what goes along", async () => {
    recordRoute("/projects/p1")
    recordApiFailure({ method: "GET", path: "/x", status: 500, request_id: "r1" })
    renderCard()
    expect(await screen.findByText("Bug")).toBeInTheDocument()
    expect(screen.getByText(PART.comment)).toHaveClass("line-clamp-5")
    const includes = screen.getByText(/^Includes:/)
    expect(includes).toHaveTextContent("run_model")
    expect(includes).toHaveTextContent("1 request id")
    expect(includes).toHaveTextContent("/projects/p1/networks/n1")
  })

  it("renders nothing when feedback is off", () => {
    renderApp(<FeedbackDraftCard part={part} />, {
      stub: http,
      auth: {
        version: { version: "1", pypsa_version: "1", mode: "server", feedback_enabled: false },
      },
    })
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
  })

  it("Send posts origin assistant with the context, then shows Sent", async () => {
    const user = userEvent.setup()
    renderCard()
    await user.click(await screen.findByRole("button", { name: "Send" }))
    const body = await posted()
    expect(body.origin).toBe("assistant")
    expect(body.kind).toBe("bug")
    expect(body.comment).toBe(PART.comment)
    expect(body.images).toEqual([])
    expect(body).not.toHaveProperty("contact")
    expect(body.diagnostics?.assistant).toEqual(PART.context)
    expect(await screen.findByText(/Sent/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
    expect(screen.queryByRole("button", { name: "See more" })).toBeNull()
  })

  it.each([
    [429, "Too many reports from this address"],
    [502, "The feedback relay could not be reached"],
  ])("a %i shows the failed state and lets Send retry", async (status, detail) => {
    const user = userEvent.setup()
    http.route("/api/v1/feedback", { detail }, status)
    renderCard()
    await user.click(await screen.findByRole("button", { name: "Send" }))
    expect(await screen.findByText(detail)).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled()
  })

  it("keeps the sent state across a remount", async () => {
    const user = userEvent.setup()
    const first = renderCard()
    await user.click(await screen.findByRole("button", { name: "Send" }))
    await screen.findByText(/Sent/)
    first.unmount()
    renderCard()
    expect(await screen.findByText(/Sent/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
  })

  it("keeps the sent state across a reload", async () => {
    const user = userEvent.setup()
    const first = renderCard()
    await user.click(await screen.findByRole("button", { name: "Send" }))
    await screen.findByText(/Sent/)
    first.unmount()
    resetSentDraftsForTests()
    renderCard()
    expect(await screen.findByText(/Sent/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
  })

  it("shows Sent when storage is blocked", async () => {
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked")
    })
    const user = userEvent.setup()
    renderCard()
    await user.click(await screen.findByRole("button", { name: "Send" }))
    expect(await screen.findByText(/Sent/)).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send" })).toBeNull()
  })

  it("See more opens the feedback dialog with the prefill", async () => {
    const user = userEvent.setup()
    renderCard()
    await user.click(await screen.findByRole("button", { name: "See more" }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "feedback",
      prefill: {
        draftId: part.id,
        kind: "bug",
        comment: PART.comment,
        origin: "assistant",
        assistant: PART.context,
      },
    })
  })
})
