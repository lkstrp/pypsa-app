/**
 * The Send-feedback dialog: images by paste, drop and picker, the diagnostics
 * switch gating what leaves, the local-only transcript snapshot, and a failed
 * send keeping the draft.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { agentKeys } from "@/lib/api/queries"
import type { AgentSessionView, FeedbackReport } from "@/lib/api/types"
import { useTabStore } from "@/workspace"
import { useActiveSessions } from "@/features/assistant"
import { recordApiFailure, resetEvidenceForTests } from "@/lib/evidence"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import { apiRequests, renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { FeedbackDialog } from "./FeedbackDialog"

type PostedReport = FeedbackReport & {
  context: { session_id?: string }
  diagnostics: { api_failures: unknown[]; snapshot: unknown }
  images: unknown[]
}

let http: FetchStub
let encoded: { type: string | undefined; width: number; quality: unknown }[]

const SLOW_FIND = { timeout: 5_000 }
const SESSION = "11111111-2222-4333-8444-555555555555"

// Pastes in one event, since a timed-out test's leftover keystrokes typed into the next test's field.
async function comment(user: ReturnType<typeof userEvent.setup>, text: string) {
  await user.click(screen.getByLabelText(/What happened/))
  await user.paste(text)
}

function renderDialog(
  mode: "local" | "server" = "server",
  path = "/projects/p1/networks/n1",
  onOpenChange: (open: boolean) => void = () => {},
) {
  // Most sinks answer 204 with no body.
  http.route("/api/v1/feedback", null, 204)
  return renderApp(<FeedbackDialog request={{ kind: "feedback" }} onOpenChange={onOpenChange} />, {
    stub: http,
    route: path,
    auth: {
      version: {
        version: "2026.9.0",
        pypsa_version: "0.35",
        mode,
        feedback_enabled: true,
      },
    },
  })
}

const VIEW: AgentSessionView = {
  id: SESSION,
  name: "Chat",
  model: "test-model",
  project_id: "p1",
  created_at: "2025-01-01T00:00:00Z",
  updated_at: "2025-01-01T00:00:00Z",
  seq: "0",
  monitors: [],
  cost: { amount: 0, currency: "EUR", unpriced: [] },
  messages: [
    {
      id: "m1",
      role: "user",
      status: "complete",
      active: true,
      created_at: "2025-01-01T00:00:00Z",
      parts_seq: "1",
      parts: { version: 1, parts: [{ type: "text", text: "hello snapshot" }] },
    },
  ],
}

function withSession() {
  useTabStore.setState({ activeProjectId: "p1" })
  useActiveSessions.setState({ activeSessions: { p1: SESSION } })
  http.route("/api/v1/agent/sessions/", [
    {
      id: SESSION,
      name: "Chat",
      model: "m",
      project_id: "p1",
      updated_at: "2025-01-01T00:00:00Z",
    },
  ])
  http.route(`/api/v1/agent/sessions/${SESSION}`, VIEW)
}

function png(name = "shot.png") {
  return new File(["x"], name, { type: "image/png" })
}

async function postedBody() {
  await vi.waitFor(
    () => expect(apiRequests(http).some((r) => r.method === "POST")).toBe(true),
    SLOW_FIND,
  )
  return apiRequests(http).find((r) => r.method === "POST")?.body as PostedReport
}

async function addViaPicker(files: File[]) {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!
  fireEvent.change(input, { target: { files } })
}

beforeEach(() => {
  http = stubFetch()
  ScriptedEventSource.reset()
  vi.stubGlobal("EventSource", ScriptedEventSource)
  encoded = []
  vi.stubGlobal(
    "createImageBitmap",
    vi.fn(async () => ({ width: 4000, height: 2000, close: () => {} })),
  )
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue({
    drawImage: () => {},
    fillRect: () => {},
  } as unknown as CanvasRenderingContext2D)
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockImplementation(function (
    this: HTMLCanvasElement,
    type?: string,
    quality?: unknown,
  ) {
    encoded.push({ type, width: this.width, quality })
    return `data:${type};base64,QUJD`
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  resetEvidenceForTests()
  useTabStore.setState({ activeProjectId: null })
  useActiveSessions.setState({ activeSessions: {} })
})

// The dialog mounts the whole app harness, which can take seconds on a loaded runner.
describe("FeedbackDialog", { timeout: 15_000 }, () => {
  it("sends kind, comment, contact and context", async () => {
    const user = userEvent.setup()
    renderDialog()

    await comment(user, "It crashed on load")
    await user.type(screen.getByLabelText(/Contact/), "me@example.org")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body).toMatchObject({
      kind: "bug",
      comment: "It crashed on load",
      contact: "me@example.org",
      context: {
        route: "/projects/p1/networks/n1",
        user_agent: expect.any(String),
      },
    })
  })

  it("shows the OS screenshot shortcut", async () => {
    renderDialog()
    expect(
      await screen.findByText(/PrtSc|Win\+Shift\+S|⌘/, undefined, SLOW_FIND),
    ).toBeInTheDocument()
  })

  it("the picker adds an image, downscaled to 2000 px, PNG staying PNG", async () => {
    const user = userEvent.setup()
    renderDialog()
    await comment(user, "with image")

    await addViaPicker([png()])
    await screen.findByRole("button", { name: /Remove shot.png/ }, SLOW_FIND)
    expect(encoded).toEqual([{ type: "image/png", width: 2000, quality: undefined }])

    await user.click(screen.getByRole("button", { name: "Send feedback" }))
    const body = await postedBody()
    expect(body.images).toEqual([{ name: "shot.png", media_type: "image/png", data: "QUJD" }])
  })

  it("anything but PNG becomes JPEG at 0.85", async () => {
    renderDialog()
    await addViaPicker([new File(["x"], "p.webp", { type: "image/webp" })])
    await screen.findByRole("button", { name: /Remove p.webp/ }, SLOW_FIND)
    expect(encoded).toEqual([{ type: "image/jpeg", width: 2000, quality: 0.85 }])
  })

  it("paste on the dialog adds an image", async () => {
    renderDialog()
    const area = await screen.findByLabelText(/What happened/, undefined, SLOW_FIND)
    fireEvent.paste(area, {
      clipboardData: { files: [png("pasted.png")], items: [] },
    })
    expect(
      await screen.findByRole("button", { name: /Remove pasted.png/ }, SLOW_FIND),
    ).toBeInTheDocument()
  })

  it("drop adds an image", async () => {
    renderDialog()
    const zone = await screen.findByTestId("feedback-images", undefined, SLOW_FIND)
    fireEvent.drop(zone, { dataTransfer: { files: [png("dropped.png")] } })
    expect(
      await screen.findByRole("button", { name: /Remove dropped.png/ }, SLOW_FIND),
    ).toBeInTheDocument()
  })

  it("refuses a 4th image and a removed one frees a slot", async () => {
    const user = userEvent.setup()
    renderDialog()
    await addViaPicker([png("a.png"), png("b.png"), png("c.png")])
    await screen.findByRole("button", { name: /Remove c.png/ }, SLOW_FIND)

    await addViaPicker([png("d.png")])
    await waitFor(() =>
      expect(toasts()).toContainEqual(
        expect.objectContaining({
          message: expect.stringMatching(/at most 3/),
        }),
      ),
    )
    expect(screen.queryByRole("button", { name: /Remove d.png/ })).not.toBeInTheDocument()

    await user.click(screen.getByRole("button", { name: /Remove a.png/ }))
    await addViaPicker([png("d.png")])
    expect(await screen.findByRole("button", { name: /Remove d.png/ })).toBeInTheDocument()
  })

  it("refuses an image over 2 MB after downscale", async () => {
    vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementation(
      () => `data:image/png;base64,${"A".repeat(3 * 1024 * 1024)}`,
    )
    renderDialog()
    await addViaPicker([png("big.png")])
    await waitFor(
      () =>
        expect(toasts()).toContainEqual(
          expect.objectContaining({ message: expect.stringMatching(/2 MB/) }),
        ),
      SLOW_FIND,
    )
    expect(screen.queryByRole("button", { name: /Remove big.png/ })).not.toBeInTheDocument()
  })

  it("refuses an image that takes the attachments over 5 MB in total", async () => {
    // 2.5M base64 characters decode to about 1.9 MB, under the per-image cap.
    vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementation(
      () => `data:image/png;base64,${"A".repeat(2_500_000)}`,
    )
    renderDialog()
    await addViaPicker([png("a.png"), png("b.png"), png("c.png")])
    await waitFor(
      () =>
        expect(toasts()).toContainEqual(
          expect.objectContaining({ message: expect.stringMatching(/5 MB in total/) }),
        ),
      SLOW_FIND,
    )
    expect(screen.getByRole("button", { name: /Remove b.png/ })).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /Remove c.png/ })).not.toBeInTheDocument()
  })

  it("logs an unexpected image failure besides the generic toast", async () => {
    const failure = new DOMException("tainted canvas", "SecurityError")
    vi.mocked(HTMLCanvasElement.prototype.toDataURL).mockImplementation(() => {
      throw failure
    })
    const logged = vi.spyOn(console, "error").mockImplementation(() => {})
    renderDialog()
    await addViaPicker([png("odd.png")])
    await waitFor(
      () =>
        expect(toasts()).toContainEqual(
          expect.objectContaining({ message: "odd.png could not be added." }),
        ),
      SLOW_FIND,
    )
    expect(logged).toHaveBeenCalledWith(failure)
  })

  it("diagnostics on sends route, errors, failures and session", async () => {
    withSession()
    recordApiFailure({
      method: "GET",
      path: "/x",
      status: 500,
      request_id: null,
    })
    const user = userEvent.setup()
    renderDialog("server")
    await comment(user, "details")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body.context.session_id).toBe(SESSION)
    expect(body.diagnostics.api_failures).toHaveLength(1)
    expect(body.diagnostics.snapshot).toBeNull()
  })

  it("diagnostics off blanks route, user agent, session, errors, failures and snapshot", async () => {
    withSession()
    recordApiFailure({
      method: "GET",
      path: "/x",
      status: 500,
      request_id: null,
    })
    const user = userEvent.setup()
    renderDialog("local")
    await user.click(screen.getByRole("switch", { name: /Include diagnostics/ }))
    await comment(user, "Private report")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body.context).toEqual({ route: "", user_agent: "" })
    expect(body.diagnostics).toEqual({
      client_errors: [],
      api_failures: [],
      snapshot: null,
    })
  })

  it("local mode attaches the transcript snapshot", async () => {
    withSession()
    const user = userEvent.setup()
    renderDialog("local")
    await comment(user, "local report")
    await user.click(screen.getByRole("button", { name: /Preview/ }))
    await screen.findByText(/Chat transcript/, undefined, SLOW_FIND)
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body.diagnostics.snapshot).toMatchObject({
      version: 1,
      model: "test-model",
      messages: [
        {
          role: "user",
          status: "complete",
          parts: { version: 1, parts: [{ type: "text", text: "hello snapshot" }] },
        },
      ],
    })
  })

  it("a failed transcript read keeps the form and sends without a snapshot", async () => {
    withSession()
    http.route(`/api/v1/agent/sessions/${SESSION}`, { detail: "boom" }, 500)
    const user = userEvent.setup()
    renderDialog("local")
    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.path.endsWith(SESSION))).toBe(true),
      SLOW_FIND,
    )
    await comment(user, "no transcript")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body.comment).toBe("no transcript")
    expect(body.diagnostics.snapshot).toBeNull()
  })

  it("a failed send keeps the draft and shows the console's error", async () => {
    const user = userEvent.setup()
    http.route("/api/v1/feedback", { detail: "Too many reports from this address" }, 429)
    renderApp(<FeedbackDialog request={{ kind: "feedback" }} onOpenChange={() => {}} />, {
      stub: http,
      auth: {
        version: {
          version: "1",
          pypsa_version: "1",
          mode: "server",
          feedback_enabled: true,
        },
      },
    })
    await comment(user, "keep me")
    await addViaPicker([png("keep.png")])
    await screen.findByRole("button", { name: /Remove keep.png/ }, SLOW_FIND)
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    expect(
      await screen.findByText(/Too many reports from this address/, undefined, SLOW_FIND),
    ).toBeInTheDocument()
    expect(screen.getByLabelText(/What happened/)).toHaveValue("keep me")
    expect(screen.getByRole("button", { name: /Remove keep.png/ })).toBeInTheDocument()
  })

  it("a bodyless 204 from the relay counts as sent and closes the dialog", async () => {
    const onOpenChange = vi.fn()
    const user = userEvent.setup()
    renderDialog("server", "/projects/p1/networks/n1", onOpenChange)
    await comment(user, "sent")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false), SLOW_FIND)
    expect(toasts()).toContainEqual(expect.objectContaining({ message: "Feedback sent" }))
  })

  it("refuses new images while the send is in flight", async () => {
    let release!: () => void
    const held = new Promise<void>((resolve) => (release = resolve))
    const user = userEvent.setup()
    renderDialog()
    http.route(
      "/api/v1/feedback",
      async () => {
        await held
        return null
      },
      204,
    )
    await comment(user, "while sending")
    await addViaPicker([png("first.png")])
    await screen.findByRole("button", { name: /Remove first.png/ }, SLOW_FIND)
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const browse = screen.getByRole("button", { name: "Browse" })
    await waitFor(() => expect(browse).toBeDisabled(), SLOW_FIND)
    expect(document.querySelector<HTMLInputElement>('input[type="file"]')).toBeDisabled()
    expect(screen.getByRole("button", { name: /Remove first.png/ })).toBeDisabled()
    await addViaPicker([png("picked.png")])
    fireEvent.paste(screen.getByLabelText(/What happened/), {
      clipboardData: { files: [png("pasted.png")], items: [] },
    })
    fireEvent.drop(screen.getByTestId("feedback-images"), {
      dataTransfer: { files: [png("dropped.png")] },
    })
    expect(encoded).toHaveLength(1)
    expect(screen.queryByRole("button", { name: /Remove (picked|pasted|dropped)/ })).toBeNull()

    release()
    const body = await postedBody()
    expect(body.images).toEqual([{ name: "first.png", media_type: "image/png", data: "QUJD" }])
  })

  it("a failed send lets images be added again", async () => {
    const user = userEvent.setup()
    renderDialog()
    http.route("/api/v1/feedback", { detail: "Too many reports" }, 429)
    await comment(user, "retry me")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))
    await screen.findByText(/Too many reports/, undefined, SLOW_FIND)

    expect(screen.getByRole("button", { name: "Browse" })).toBeEnabled()
    await addViaPicker([png("again.png")])
    expect(
      await screen.findByRole("button", { name: /Remove again.png/ }, SLOW_FIND),
    ).toBeInTheDocument()
  })

  it("local mode reads the transcript once at open and opens no stream", async () => {
    withSession()
    const user = userEvent.setup()
    const { client } = renderDialog("local")
    await vi.waitFor(
      () => expect(apiRequests(http).some((r) => r.path.endsWith(SESSION))).toBe(true),
      SLOW_FIND,
    )
    await user.click(screen.getByRole("button", { name: /Preview/ }))
    await screen.findByText(/Chat transcript/, undefined, SLOW_FIND)
    expect(ScriptedEventSource.instances).toHaveLength(0)

    // The assistant panel's stream writing the shared cache leaves the report as opened.
    client.setQueryData<AgentSessionView>(agentKeys.session(SESSION), {
      ...VIEW,
      messages: [
        {
          ...VIEW.messages![0],
          parts: { version: 1, parts: [{ type: "text", text: "later edit" }] },
        },
      ],
    })
    await comment(user, "frozen")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(JSON.stringify(body.diagnostics.snapshot)).toContain("hello snapshot")
    expect(JSON.stringify(body.diagnostics.snapshot)).not.toContain("later edit")
  })
})
