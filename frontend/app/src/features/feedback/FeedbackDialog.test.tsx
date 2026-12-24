/**
 * The Send-feedback dialog: images by paste, drop and picker, the diagnostics
 * switch gating what leaves, the local-only transcript snapshot, and a failed
 * send keeping the draft.
 */
import { cleanup, fireEvent, renderHook, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { agentKeys } from "@/lib/api/queries"
import type { AgentSessionView, FeedbackReport } from "@/lib/api/types"
import { useLayoutStore, type TabDescriptor } from "@/workspace"
import { seedTabs } from "@/workspace/layout/test-support"
import { useThemeStore } from "@/lib/theme"
import { useMapDocStore } from "@/features/map"
import { useActiveSessions } from "@/features/assistant"
import {
  installEvidence,
  recordApiFailure,
  recordRoute,
  resetEvidenceForTests,
} from "@/lib/evidence"
import { ScriptedEventSource } from "@/test/scripted-event-source"
import {
  ME,
  NETWORK_ENTRY,
  PROJECT,
  apiRequests,
  renderApp,
  routeProject,
  stubFetch,
  toasts,
  type FetchStub,
} from "@/test/query-harness"
import type { FeedbackPrefill } from "@/lib/stores/dialogs"
import { FeedbackDialog } from "./FeedbackDialog"
import { useDraftSent } from "./sent-drafts"
import { capturePage } from "./capture"

vi.mock("./capture", async (orig) => ({
  ...(await orig<typeof import("./capture")>()),
  capturePage: vi.fn(),
}))
vi.mock("./RegionSelector", () => ({
  RegionSelector: ({ onDone }: { onDone: (rect: unknown) => void }) => (
    <div data-testid="region-selector">
      <button onClick={() => onDone({ x: 1, y: 2, width: 30, height: 40 })}>pick region</button>
      <button onClick={() => onDone(null)}>cancel region</button>
    </div>
  ),
}))

type PostedReport = FeedbackReport & {
  context: { session_id?: string }
  diagnostics: {
    api_failures: unknown[]
    client_warnings: { message: string }[]
    environment: NonNullable<FeedbackReport["diagnostics"]>["environment"]
    snapshot: unknown
  }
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
  me?: { email?: string | null } | null,
  prefill?: FeedbackPrefill,
) {
  // Most sinks answer 204 with no body.
  http.route("/api/v1/feedback", null, 204)
  return renderApp(
    <FeedbackDialog request={{ kind: "feedback", prefill }} onOpenChange={onOpenChange} />,
    {
      stub: http,
      route: path,
      auth: {
        ...(me === undefined ? {} : { me: me && { ...ME, ...me } }),
        version: {
          version: "2026.9.0",
          pypsa_version: "0.35",
          mode,
          feedback_enabled: true,
        },
      },
    },
  )
}

const VIEW: AgentSessionView = {
  id: SESSION,
  name: "Chat",
  node_models: {},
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
  useLayoutStore.setState({ activeProjectId: "p1" })
  useActiveSessions.setState({ activeSessions: { p1: SESSION } })
  http.route("/api/v1/agent/sessions/", [
    {
      id: SESSION,
      name: "Chat",
      node_models: {},
      project_id: "p1",
      updated_at: "2025-01-01T00:00:00Z",
      running: false,
    },
  ])
  http.route(`/api/v1/agent/sessions/${SESSION}`, VIEW)
}

// Disabled while a local transcript is still loading, so the frozen report cannot miss it.
async function openWhatsSent(user: ReturnType<typeof userEvent.setup>) {
  const open = screen.getByRole("button", { name: /See what.s sent/ })
  await vi.waitFor(() => expect(open).toBeEnabled(), SLOW_FIND)
  await user.click(open)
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
  useLayoutStore.setState({ activeProjectId: null })
  useActiveSessions.setState({ activeSessions: {} })
})

// The network name is a stamped one: the network id is its path, which carries an unstamped name.
const NAMES = ["Secret Project", "Secret Network", "Secret Map", "Secret Layer"]

/** Seeds the tabs, map draft, theme, viewport, routes and a console warning a report reads. */
function seedEnvironment(tab: "map" | "none" | "network" = "map") {
  const descs: Record<"map" | "network", TabDescriptor> = {
    map: { kind: "map", projectId: "p1", mapId: "m1" },
    network: { kind: "network", projectId: "p1", path: "n1" },
  }
  withSession()
  routeProject(
    http,
    { ...PROJECT, id: "p1", name: NAMES[0] },
    {
      networks: [{ ...NETWORK_ENTRY, path: "n1", name: NAMES[1] }],
    },
  )
  if (tab === "none") seedTabs([], {}, "p1")
  else seedTabs([descs[tab]], tab === "map" ? { fields: { cam: "10.5,50.25,6.5" } } : {})
  useMapDocStore.setState({
    drafts: {
      m1: {
        name: NAMES[2],
        spec: {
          version: 1,
          layers: [
            {
              id: "l1",
              type: "points",
              visible: true,
              name: NAMES[3],
              params: {},
              source: { kind: "file", path: "a.nc", hash: "h" },
            },
            {
              id: "l2",
              type: "lines",
              visible: false,
              params: {},
              source: { kind: "file", path: "a.nc", hash: "h" },
            },
          ],
        },
        token: 1,
        nameDirty: false,
        projectId: "p1",
        dirty: false,
        saving: false,
      },
    },
  })
  useThemeStore.setState({ isDark: true })
  vi.stubGlobal("innerWidth", 1280)
  vi.stubGlobal("innerHeight", 800)
  vi.stubGlobal("devicePixelRatio", 2)
  recordRoute("/a")
  recordRoute("/b")
  console.warn("careful")
}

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

  it("an unprefilled open sends origin dialog and no assistant block", async () => {
    const user = userEvent.setup()
    renderDialog()
    await comment(user, "plain")
    await user.click(screen.getByRole("button", { name: "Send feedback" }))
    const body = await postedBody()
    expect(body.origin).toBe("dialog")
    expect(body.diagnostics).not.toHaveProperty("assistant")
  })

  describe("prefilled from an assistant draft", () => {
    const PREFILL: FeedbackPrefill = {
      draftId: "draft-1",
      kind: "idea",
      comment: "Drafted comment",
      origin: "assistant",
      assistant: {
        message_id: "99999999-2222-4333-8444-555555555555",
        tool_calls: [
          {
            name: "run_model",
            args: '{"config": "base.yaml"}',
            error: "solver exploded",
          },
        ],
      },
    }

    it("starts from the draft, sends origin and context, and marks the draft sent", async () => {
      localStorage.removeItem("pypsa-feedback-draft-sent:draft-1")
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, undefined, PREFILL)
      expect(await screen.findByLabelText(/What would help/, {}, SLOW_FIND)).toHaveValue(
        "Drafted comment",
      )
      expect(screen.getByRole("button", { name: "Idea" })).toHaveAttribute("aria-pressed", "true")
      const sent = renderHook(() => useDraftSent("draft-1"))
      expect(sent.result.current).toBe(false)

      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      const body = await postedBody()
      expect(body).toMatchObject({
        kind: "idea",
        comment: "Drafted comment",
        origin: "assistant",
        diagnostics: { assistant: PREFILL.assistant },
      })
      await waitFor(() => expect(sent.result.current).toBe(true))
    })

    it("What's sent shows Origin, Turn and Tool calls with the error", async () => {
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, undefined, PREFILL)
      await openWhatsSent(user)
      expect(screen.getByText("Origin")).toBeInTheDocument()
      expect(screen.getByText(PREFILL.assistant.message_id)).toBeInTheDocument()
      expect(screen.getByText("run_model")).toBeInTheDocument()
      expect(screen.getByText('{"config": "base.yaml"}')).toBeInTheDocument()
      expect(screen.getByText("solver exploded")).toBeInTheDocument()
    })

    it("What's sent shows Origin with diagnostics off", async () => {
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, undefined, PREFILL)
      await screen.findByLabelText(/What would help/, {}, SLOW_FIND)
      await user.click(screen.getByRole("switch", { name: /Include diagnostics/ }))
      await openWhatsSent(user)
      expect(screen.getByText("Origin")).toBeInTheDocument()
      expect(screen.queryByText("run_model")).not.toBeInTheDocument()
    })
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

  it("a drop on the title area adds an image, and the overlay follows the drag", async () => {
    renderDialog()
    const title = await screen.findByRole("heading", { name: "Send feedback" }, SLOW_FIND)
    const files = { types: ["Files"], files: [png("dropped.png")] }
    expect(screen.queryByText("Drop to attach")).toBeNull()
    fireEvent.dragEnter(title, { dataTransfer: files })
    expect(screen.getByText("Drop to attach")).toBeInTheDocument()
    fireEvent.dragLeave(title, { dataTransfer: files })
    expect(screen.queryByText("Drop to attach")).toBeNull()

    fireEvent.dragEnter(title, { dataTransfer: files })
    fireEvent.drop(title, { dataTransfer: files })
    expect(screen.queryByText("Drop to attach")).toBeNull()
    expect(
      await screen.findByRole("button", { name: /Remove dropped.png/ }, SLOW_FIND),
    ).toBeInTheDocument()
  })

  it("ignores drags that carry no files", async () => {
    renderDialog()
    const title = await screen.findByRole("heading", { name: "Send feedback" }, SLOW_FIND)
    fireEvent.dragEnter(title, {
      dataTransfer: { types: ["text/plain"], files: [] },
    })
    expect(screen.queryByText("Drop to attach")).toBeNull()
  })

  it("takes no drop on the What's sent view", async () => {
    const user = userEvent.setup()
    renderDialog()
    await comment(user, "frozen")
    await openWhatsSent(user)
    const heading = screen.getByRole("heading", { name: "What's sent" })
    const files = { types: ["Files"], files: [png("late.png")] }
    fireEvent.dragEnter(heading, { dataTransfer: files })
    expect(screen.queryByText("Drop to attach")).toBeNull()
    fireEvent.drop(heading, { dataTransfer: files })
    await new Promise((r) => setTimeout(r, 100))
    expect(encoded).toHaveLength(0)
  })

  describe("capture", () => {
    const rect = { x: 1, y: 2, width: 30, height: 40 }

    it("attaches the captured file and counts it", async () => {
      vi.mocked(capturePage).mockResolvedValue(png("captured.png"))
      const user = userEvent.setup()
      renderDialog()
      await user.click(
        await screen.findByRole("button", { name: "Capture part of the page" }, SLOW_FIND),
      )
      await user.click(screen.getByRole("button", { name: "pick region" }))

      expect(
        await screen.findByRole("button", { name: /Remove captured.png/ }, SLOW_FIND),
      ).toBeInTheDocument()
      expect(capturePage).toHaveBeenCalledWith(rect)
      expect(screen.getByText("1 of 3")).toBeInTheDocument()
    })

    it("cancel attaches nothing and keeps the draft", async () => {
      const user = userEvent.setup()
      renderDialog()
      await comment(user, "my draft")
      await user.type(screen.getByLabelText(/Contact/), "me@example.org")
      await user.click(screen.getByRole("button", { name: "Capture part of the page" }))
      await user.click(screen.getByRole("button", { name: "cancel region" }))

      expect(await screen.findByLabelText(/What happened/, undefined, SLOW_FIND)).toHaveValue(
        "my draft",
      )
      expect(screen.getByLabelText(/Contact/)).toHaveValue("me@example.org")
      expect(capturePage).not.toHaveBeenCalled()
      expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull()
    })

    it("hides the dialog while selecting and brings it back", async () => {
      const user = userEvent.setup()
      renderDialog()
      await user.click(
        await screen.findByRole("button", { name: "Capture part of the page" }, SLOW_FIND),
      )
      expect(screen.getByTestId("region-selector")).toBeInTheDocument()
      expect(screen.queryByRole("dialog")).toBeNull()
      await user.click(screen.getByRole("button", { name: "cancel region" }))
      expect(await screen.findByRole("dialog", undefined, SLOW_FIND)).toBeInTheDocument()
      expect(screen.queryByTestId("region-selector")).toBeNull()
    })

    it("covers the page while the capture renders", async () => {
      let finish!: (file: File) => void
      vi.mocked(capturePage).mockReturnValue(new Promise<File>((r) => (finish = r)))
      const user = userEvent.setup()
      renderDialog()
      await user.click(
        await screen.findByRole("button", { name: "Capture part of the page" }, SLOW_FIND),
      )
      await user.click(screen.getByRole("button", { name: "pick region" }))

      const shield = await screen.findByTestId("capture-shield", undefined, SLOW_FIND)
      expect(shield).toHaveAttribute("data-capture-exclude")
      expect(screen.getByRole("status", { name: "Capturing" })).toBeInTheDocument()
      finish(png("captured.png"))
      await screen.findByRole("button", { name: /Remove captured.png/ }, SLOW_FIND)
      expect(screen.queryByTestId("capture-shield")).toBeNull()
    })

    it("a failing capture toasts and keeps the form", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {})
      vi.mocked(capturePage).mockRejectedValue(new Error("boom"))
      const user = userEvent.setup()
      renderDialog()
      await comment(user, "still here")
      await user.click(screen.getByRole("button", { name: "Capture part of the page" }))
      await user.click(screen.getByRole("button", { name: "pick region" }))

      await waitFor(
        () =>
          expect(toasts()).toContainEqual(
            expect.objectContaining({ message: "The capture failed." }),
          ),
        SLOW_FIND,
      )
      expect(await screen.findByLabelText(/What happened/, undefined, SLOW_FIND)).toHaveValue(
        "still here",
      )
    })

    it("disables Capture and Upload at 3 images", async () => {
      renderDialog()
      await addViaPicker([png("a.png"), png("b.png"), png("c.png")])
      await screen.findByRole("button", { name: /Remove c.png/ }, SLOW_FIND)
      expect(screen.getByRole("button", { name: /Upload/ })).toBeDisabled()
      expect(screen.queryByRole("button", { name: "Capture part of the page" })).toBeNull()
      expect(screen.getByText("3 of 3")).toBeInTheDocument()
    })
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
          expect.objectContaining({
            message: expect.stringMatching(/5 MB in total/),
          }),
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
      client_warnings: [],
      api_failures: [],
      environment: null,
      snapshot: null,
    })
  })

  describe("environment", () => {
    async function send(diagnostics = true) {
      const user = userEvent.setup()
      renderDialog("server")
      if (!diagnostics) {
        await user.click(screen.getByRole("switch", { name: /Include diagnostics/ }))
      }
      await comment(user, "details")
      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      return postedBody()
    }

    it("on sends the environment and warnings", async () => {
      installEvidence()
      seedEnvironment()
      const body = await send()
      expect(body.diagnostics.environment).toEqual({
        viewport: { width: 1280, height: 800, device_pixel_ratio: 2 },
        webgl: { webgl2: true, renderer: "Test GPU" },
        theme: "dark",
        project_id: "p1",
        network_id: null,
        map: {
          center: [10.5, 50.25],
          zoom: 6.5,
          layers: [
            { id: "l1", type: "points", visible: true },
            { id: "l2", type: "lines", visible: false },
          ],
        },
        recent_routes: ["/a", "/b"],
      })
      expect(body.diagnostics.client_warnings).toHaveLength(1)
      expect(body.diagnostics.client_warnings[0].message).toContain("careful")
    })

    it("off sends no environment and no warnings", async () => {
      installEvidence()
      seedEnvironment()
      const body = await send(false)
      expect(body.diagnostics.environment).toBeNull()
      expect(body.diagnostics.client_warnings).toEqual([])
    })

    it("without a map tab the map is null", async () => {
      seedEnvironment("none")
      const body = await send()
      expect(body.diagnostics.environment?.map).toBeNull()
    })

    it("a network tab gives its path as network id", async () => {
      seedEnvironment("network")
      const body = await send()
      expect(body.diagnostics.environment).toMatchObject({
        network_id: "n1",
        map: null,
      })
    })

    it("carries the ids but none of the names", async () => {
      seedEnvironment()
      const body = await send()
      const json = JSON.stringify(body)
      expect(json).toContain('"project_id":"p1"')
      expect(json).toContain('"id":"l1"')
      for (const name of NAMES) expect(json).not.toContain(name)
    })

    it("carries the network id but not the network or project name", async () => {
      seedEnvironment("network")
      const body = await send()
      const json = JSON.stringify(body)
      expect(json).toContain('"network_id":"n1"')
      expect(json).toContain('"project_id":"p1"')
      for (const name of NAMES) expect(json).not.toContain(name)
    })
  })

  it("local mode attaches the transcript snapshot", async () => {
    withSession()
    const user = userEvent.setup()
    renderDialog("local")
    await comment(user, "local report")
    await openWhatsSent(user)
    await screen.findByText(/Chat transcript/, undefined, SLOW_FIND)
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(body.diagnostics.snapshot).toMatchObject({
      version: 1,
      node_models: {},
      messages: [
        {
          role: "user",
          status: "complete",
          parts: {
            version: 1,
            parts: [{ type: "text", text: "hello snapshot" }],
          },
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

    const browse = screen.getByRole("button", { name: /Upload/ })
    await waitFor(() => expect(browse).toBeDisabled(), SLOW_FIND)
    expect(document.querySelector<HTMLInputElement>('input[type="file"]')).toBeDisabled()
    expect(screen.getByRole("button", { name: /Remove first.png/ })).toBeDisabled()
    await addViaPicker([png("picked.png")])
    fireEvent.paste(screen.getByLabelText(/What happened/), {
      clipboardData: { files: [png("pasted.png")], items: [] },
    })
    fireEvent.drop(screen.getByRole("heading", { name: "Send feedback" }), {
      dataTransfer: { types: ["Files"], files: [png("dropped.png")] },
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

    expect(screen.getByRole("button", { name: /Upload/ })).toBeEnabled()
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
    await comment(user, "frozen")
    await openWhatsSent(user)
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
    await user.click(screen.getByRole("button", { name: "Back" }))
    await user.click(screen.getByRole("button", { name: "Send feedback" }))

    const body = await postedBody()
    expect(JSON.stringify(body.diagnostics.snapshot)).toContain("hello snapshot")
    expect(JSON.stringify(body.diagnostics.snapshot)).not.toContain("later edit")
  })

  describe("contact", () => {
    it("is prefilled from the user's email and sent", async () => {
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, {
        email: "alice@example.org",
      })
      const field = await screen.findByLabelText(/Contact/, undefined, SLOW_FIND)
      await vi.waitFor(() => expect(field).toHaveValue("alice@example.org"), SLOW_FIND)
      await comment(user, "hi")
      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      expect((await postedBody()).contact).toBe("alice@example.org")
    })

    it.each([
      ["no email", { email: null }],
      ["no user", null],
    ])("stays empty with %s, never using the username", async (_name, me) => {
      renderDialog("server", undefined, undefined, me)
      expect(await screen.findByLabelText(/Contact/, undefined, SLOW_FIND)).toHaveValue("")
      expect(screen.queryByRole("button", { name: "Clear contact" })).toBeNull()
    })

    it("clear empties it and the send omits contact", async () => {
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, {
        email: "alice@example.org",
      })
      await user.click(await screen.findByRole("button", { name: "Clear contact" }, SLOW_FIND))
      expect(screen.getByLabelText(/Contact/)).toHaveValue("")
      expect(screen.queryByRole("button", { name: "Clear contact" })).toBeNull()
      await comment(user, "hi")
      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      expect("contact" in (await postedBody())).toBe(false)
    })
  })

  describe("What's sent", () => {
    it("lists every client error and failed call", async () => {
      vi.spyOn(console, "error").mockImplementation(() => {})
      installEvidence()
      console.error("first kaboom")
      console.error("second kaboom")
      recordApiFailure({
        method: "GET",
        path: "/api/v1/a",
        status: 500,
        request_id: "req-aaa",
      })
      recordApiFailure({
        method: "POST",
        path: "/api/v1/b",
        status: 404,
        request_id: null,
      })
      const user = userEvent.setup()
      renderDialog("server")
      await comment(user, "details")
      await openWhatsSent(user)

      expect(screen.getByRole("heading", { name: "What's sent" })).toBeInTheDocument()
      for (const text of [/first kaboom/, /second kaboom/, "/api/v1/a", "/api/v1/b", "req-aaa"]) {
        expect(screen.getByText(text)).toBeInTheDocument()
      }
      expect(screen.getByText("2026.9.0")).toBeInTheDocument()
      expect(screen.getByText("server")).toBeInTheDocument()
      expect(screen.getByText("details")).toBeInTheDocument()
    })

    it("lists the environment, layers, routes and warnings", async () => {
      vi.spyOn(console, "warn").mockImplementation(() => {})
      installEvidence()
      seedEnvironment()
      const user = userEvent.setup()
      renderDialog("server")
      await comment(user, "details")
      await openWhatsSent(user)

      expect(screen.getByRole("heading", { name: "Environment" })).toBeInTheDocument()
      expect(screen.getByText("1280 × 800 at 2x")).toBeInTheDocument()
      expect(screen.getByText("WebGL2 · Test GPU")).toBeInTheDocument()
      expect(screen.getByText("Dark")).toBeInTheDocument()
      expect(screen.getByText("p1")).toBeInTheDocument()
      expect(screen.getByText("10.5, 50.25 at zoom 6.5")).toBeInTheDocument()
      expect(screen.getByText("l1 points visible")).toBeInTheDocument()
      expect(screen.getByText("l2 lines hidden")).toBeInTheDocument()
      expect(screen.getByText("/a")).toBeInTheDocument()
      expect(screen.getByText("/b")).toBeInTheDocument()
      expect(screen.getByText("Warnings")).toBeInTheDocument()
      expect(screen.getByText(/careful/)).toBeInTheDocument()
    })

    it("says so when no map is open", async () => {
      seedEnvironment("none")
      const user = userEvent.setup()
      renderDialog("server")
      await comment(user, "details")
      await openWhatsSent(user)

      expect(screen.getByText("No map open")).toBeInTheDocument()
    })

    it("with diagnostics off shows no environment or warnings", async () => {
      vi.spyOn(console, "warn").mockImplementation(() => {})
      installEvidence()
      seedEnvironment()
      const user = userEvent.setup()
      renderDialog("server")
      await user.click(screen.getByRole("switch", { name: /Include diagnostics/ }))
      await comment(user, "private")
      await openWhatsSent(user)

      expect(screen.queryByRole("heading", { name: "Environment" })).toBeNull()
      expect(screen.queryByText("1280 × 800 at 2x")).toBeNull()
      expect(screen.queryByText("l1 points visible")).toBeNull()
      expect(screen.queryByText("/a")).toBeNull()
      expect(screen.queryByText("Warnings")).toBeNull()
      expect(screen.queryByText(/careful/)).toBeNull()
    })

    it("with diagnostics off shows the note and no lists", async () => {
      recordApiFailure({
        method: "GET",
        path: "/api/v1/a",
        status: 500,
        request_id: null,
      })
      const user = userEvent.setup()
      renderDialog("server")
      await user.click(screen.getByRole("switch", { name: /Include diagnostics/ }))
      await comment(user, "private")
      await openWhatsSent(user)

      expect(screen.getByText("Only the app version and mode are sent.")).toBeInTheDocument()
      expect(screen.queryByText("/api/v1/a")).toBeNull()
      expect(screen.queryByText("Client errors")).toBeNull()
    })

    it("cannot be opened with an empty comment", async () => {
      const user = userEvent.setup()
      renderDialog()
      const open = screen.getByRole("button", { name: /See what.s sent/ })
      expect(open).toBeDisabled()
      await comment(user, "now it has text")
      await vi.waitFor(() => expect(open).toBeEnabled(), SLOW_FIND)
    })

    it("takes no pasted image while open", async () => {
      const user = userEvent.setup()
      renderDialog()
      await comment(user, "pics")
      await openWhatsSent(user)
      fireEvent.paste(screen.getByRole("heading", { name: "What's sent" }), {
        clipboardData: { files: [png("late.png")], items: [] },
      })
      await new Promise((r) => setTimeout(r, 100))
      expect(screen.queryByText("late.png")).toBeNull()
    })

    it("shows each image with its size and count", async () => {
      const user = userEvent.setup()
      renderDialog()
      await comment(user, "pics")
      await addViaPicker([png("shot.png")])
      await screen.findByRole("button", { name: /Remove shot.png/ }, SLOW_FIND)
      await openWhatsSent(user)
      expect(screen.getByText("shot.png")).toBeInTheDocument()
      expect(screen.getByText("1 of 3")).toBeInTheDocument()
      expect(screen.getByText("3 B")).toBeInTheDocument()
    })

    it("Back keeps kind, comment, contact and images", async () => {
      const user = userEvent.setup()
      renderDialog()
      await user.click(screen.getByRole("button", { name: "Idea" }))
      await user.click(screen.getByLabelText(/What would help/))
      await user.paste("my idea")
      await user.type(screen.getByLabelText(/Contact/), "me@example.org")
      await addViaPicker([png("keep.png")])
      await screen.findByRole("button", { name: /Remove keep.png/ }, SLOW_FIND)
      await openWhatsSent(user)
      await user.click(screen.getByRole("button", { name: "Back to the report" }))

      expect(screen.getByLabelText(/What would help/)).toHaveValue("my idea")
      expect(screen.getByLabelText(/Contact/)).toHaveValue("me@example.org")
      expect(screen.getByRole("button", { name: "Idea" })).toHaveAttribute("aria-pressed", "true")
      expect(screen.getByRole("button", { name: /Remove keep.png/ })).toBeInTheDocument()
    })

    it("Send from the view posts the same payload as the form", async () => {
      const user = userEvent.setup()
      renderDialog("server", undefined, undefined, {
        email: "alice@example.org",
      })
      await comment(user, "same")
      await addViaPicker([png("s.png")])
      await screen.findByRole("button", { name: /Remove s.png/ }, SLOW_FIND)
      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      const fromForm = await postedBody()

      cleanup()
      http.requests.length = 0
      renderDialog("server", undefined, undefined, {
        email: "alice@example.org",
      })
      await comment(user, "same")
      await addViaPicker([png("s.png")])
      await screen.findByRole("button", { name: /Remove s.png/ }, SLOW_FIND)
      await openWhatsSent(user)
      await user.click(screen.getByRole("button", { name: "Send feedback" }))
      expect(await postedBody()).toEqual(fromForm)
    })
  })
})
