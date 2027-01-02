/** What the shell closes, restores and still lets the user open on a narrowing window. */
import { act, fireEvent, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { isMac } from "@/lib/keys"
import { reportDoc } from "@/test/fixtures/documents"
import {
  ME,
  EMPTY_CONTENTS,
  LIST_META,
  PROJECT,
  renderApp,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
import { bindUser } from "@/lib/user-storage"
import { LAYOUT_STORAGE_KEY } from "@/workspace/layout/store"
import { inspectorOpen, openTab, rendererOf, useLayoutStore } from "@/workspace"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import WorkspaceShell from "@/workspace/WorkspaceShell"
import { AppShell } from "./AppShell"
import { useShellStore } from "./store"

vi.mock("@/features/reports/ReportTab", () => ({
  default: () => <p>report pane</p>,
}))

const REPORT = { kind: "report" as const, reportId: "r1", projectId: "p1" }
const REF = { kind: "report" as const, id: "r1" }
const MOD = isMac ? "Meta" : "Control"

const width = window.innerWidth
let inspector: unknown

beforeEach(() => {
  bindUser(ME.id)
  resetLayoutStore()
  useShellStore.setState(useShellStore.getInitialState())
  const kind = rendererOf("report")!
  inspector = kind.inspector
  kind.inspector = [{ id: "a", label: "Alpha section", component: () => <p>section body</p> }]
})

afterEach(() => {
  rendererOf("report")!.inspector = inspector as never
  window.innerWidth = width
})

/** A column with a draft of its own, which a remount would lose. */
function Composer() {
  return (
    <div data-slot="ai-prompt-input">
      <textarea aria-label="Message" />
    </div>
  )
}

const resize = (to: number) =>
  act(() => {
    window.innerWidth = to
    window.dispatchEvent(new Event("resize"))
  })

const renderShell = async () => {
  const stub = stubFetch()
  const project = { ...PROJECT, id: "p1", effective_role: "owner" as const }
  stub.route("/api/v1/projects/", {
    data: [project],
    meta: { ...LIST_META, count: 1, total: 1 },
  })
  routeProject(stub, project, { contents: EMPTY_CONTENTS })
  stub.route("/api/v1/projects/p1/documents/r2", () =>
    reportDoc({ id: "r2", name: "Second", project_id: "p1" }),
  )
  stub.route("/api/v1/projects/p1/documents/r1", () =>
    reportDoc({ id: "r1", name: "Overview", project_id: "p1" }),
  )
  renderApp(
    <Routes>
      <Route element={<AppShell />}>
        <Route
          path="/projects/:projectId/*"
          element={<WorkspaceShell assistant={() => <Composer />} home={() => <p>home</p>} />}
        />
      </Route>
    </Routes>,
    { route: "/projects/p1", stub },
  )
  await screen.findByRole("region", { name: "Chat" })
}

/** A report tab with the Explorer, the inspector and the chat open. */
const renderAll = async ({ inspectorOn = true } = {}) => {
  await renderShell()
  act(() => {
    openTab(REPORT)
    useShellStore.getState().openView("p1", "explorer")
    useLayoutStore.getState().setInspector(REF, inspectorOn)
  })
  await screen.findByText("report pane")
}

const explorer = () => screen.queryByRole("region", { name: "Explorer" })
const explorerIcon = () => screen.getByRole("button", { name: "Explorer" })
const column = () => screen.queryByRole("complementary", { name: "Inspector" })
const button = () => screen.getByRole("button", { name: "Inspector" })
const stored = () => ({
  view: useShellStore.getState().views.p1,
  inspector: inspectorOpen(useLayoutStore.getState(), REF),
})

describe("the closing order", () => {
  it("closes the view, then the inspector, and brings both back", async () => {
    await renderAll()
    resize(1600)
    expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
    expect(column()).toBeInTheDocument()

    resize(1400)
    expect(explorer()).toBeNull()
    expect(column()).toBeInTheDocument()
    expect(stored()).toEqual({ view: "explorer", inspector: true })

    resize(1100)
    expect(explorer()).toBeNull()
    expect(column()).toBeNull()
    expect(stored()).toEqual({ view: "explorer", inspector: true })

    resize(1600)
    expect(explorer()).toBeInTheDocument()
    expect(column()).toBeInTheDocument()
    expect(stored()).toEqual({ view: "explorer", inspector: true })
  })
})

describe("what the user closed", () => {
  it("keeps a view the user closed closed after narrowing and widening", async () => {
    await renderAll()
    resize(1600)
    await screen.findByRole("region", { name: "Explorer" })
    await userEvent.click(explorerIcon())
    resize(1100)
    resize(1600)
    expect(explorer()).toBeNull()
    expect(explorerIcon()).toHaveAttribute("aria-expanded", "false")
  })

  it("marks the rail icon of a view the window closed, and a click unwants it", async () => {
    await renderAll()
    resize(1400)
    expect(explorerIcon()).toHaveAttribute("aria-expanded", "false")
    expect(explorerIcon()).toHaveAccessibleDescription(
      "Closed to make room. Returns when the window is wider.",
    )
    await userEvent.click(explorerIcon())
    expect(explorerIcon()).not.toHaveAccessibleDescription()
    resize(1600)
    expect(explorer()).toBeNull()
  })

  it("closes the view earlier for a wider chat", async () => {
    await renderAll()
    resize(1500)
    expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
    act(() =>
      useLayoutStore.getState().setSizes("workspace-split", { assistant: 45, "editor-area": 55 }),
    )
    expect(explorer()).toBeNull()
  })
})

describe("the inspector opened by hand while narrow", () => {
  it("opens over the content and closes again", async () => {
    await renderAll()
    resize(1100)
    expect(button()).toHaveAttribute("aria-pressed", "false")
    await userEvent.click(button())
    expect(column()).toBeInTheDocument()
    expect(button()).toHaveAttribute("aria-pressed", "true")
    await userEvent.click(button())
    expect(column()).toBeNull()
    expect(stored().inspector).toBe(true)
    resize(1600)
    expect(column()).toBeInTheDocument()
  })

  it("stays through widening and no longer floats", async () => {
    await renderAll()
    resize(1100)
    await userEvent.click(button())
    resize(1600)
    expect(column()).toBeInTheDocument()
    expect(useLayoutStore.getState().floating.inspector).toBeNull()
  })

  it("opens one the user had closed, by button and by key", async () => {
    await renderAll({ inspectorOn: false })
    resize(1100)
    await userEvent.click(button())
    expect(column()).toBeInTheDocument()
    await userEvent.keyboard(`{${MOD}>}i{/${MOD}}`)
    expect(column()).toBeNull()
    await userEvent.keyboard(`{${MOD}>}i{/${MOD}}`)
    expect(column()).toBeInTheDocument()
  })

  it("is still open after a visit to a tab with its inspector closed", async () => {
    await renderAll()
    act(() => openTab({ ...REPORT, reportId: "r2" }))
    act(() => useLayoutStore.getState().activate(REF))
    resize(800)
    await userEvent.click(button())
    act(() => useLayoutStore.getState().activate({ kind: "report", id: "r2" }))
    expect(column()).toBeNull()
    act(() => useLayoutStore.getState().activate(REF))
    expect(column()).toBeInTheDocument()
  })

  it("never closes from the button of an unfocused group", async () => {
    await renderAll()
    resize(1920)
    act(() => {
      const ref = { kind: "report" as const, id: "r2" }
      useLayoutStore.getState().newGroup(ref, "right", null, { ...REPORT, reportId: "r2" })
    })
    const first = () =>
      within(screen.getByRole("region", { name: "Tab group 1" })).getByRole("button", {
        name: "Inspector",
      })
    // Two groups beside the view leave no room, so the inspector opens over the content.
    await userEvent.click(await waitFor(first))
    expect(first()).toHaveAttribute("aria-pressed", "true")
    act(() => useLayoutStore.getState().focusGroup("g2"))
    await userEvent.click(first())
    expect(first()).toHaveAttribute("aria-pressed", "true")
    expect(column()).toBeInTheDocument()
  })
})

describe("a project with no tab", () => {
  it("keeps the view and the chat", async () => {
    await renderShell()
    act(() => useShellStore.getState().openView("p1", "explorer"))
    resize(800)
    expect(await screen.findByRole("region", { name: "Explorer" })).toBeInTheDocument()
    expect(screen.getByRole("region", { name: "Chat" })).toBeInTheDocument()
  })
})

const chat = () => screen.getByRole("region", { name: "Chat" })
/** The column stays mounted while closed, out of reach behind `inert`. */
const chatReachable = () => !chat().closest("[inert]")
const toggle = () => userEvent.keyboard(`{${MOD}>}j{/${MOD}}`)
const persisted = () => {
  const { frame } = JSON.parse(localStorage.getItem(`${LAYOUT_STORAGE_KEY}:${ME.id}`)!).state
  return { chatHidden: frame.chatHidden, sizes: frame.sizes }
}
const SPLIT = { "workspace-split": { assistant: 30, "editor-area": 70 } }

describe("the window closing the chat", () => {
  it("closes it below the minimum and brings it back, leaving the stored state", async () => {
    useLayoutStore.setState((s) => ({ frame: { ...s.frame, sizes: SPLIT } }))
    await renderAll()
    resize(900)
    expect(chatReachable()).toBe(true)
    resize(800)
    expect(chatReachable()).toBe(false)
    expect(persisted()).toEqual({ chatHidden: false, sizes: SPLIT })
    resize(900)
    expect(chatReachable()).toBe(true)
    expect(persisted()).toEqual({ chatHidden: false, sizes: SPLIT })
  })

  it("leaves a chat the user hid hidden after narrowing and widening", async () => {
    await renderAll()
    resize(1600)
    await toggle()
    resize(800)
    resize(1600)
    expect(chatReachable()).toBe(false)
  })

  it("keeps both groups and steps aside", async () => {
    await renderAll()
    resize(1920)
    act(() => {
      const ref = { kind: "report" as const, id: "r2" }
      useLayoutStore.getState().newGroup(ref, "right", null, { ...REPORT, reportId: "r2" })
    })
    resize(1300)
    expect(screen.getByRole("region", { name: "Tab group 1" })).toBeInTheDocument()
    expect(screen.getByRole("region", { name: "Tab group 2" })).toBeInTheDocument()
    expect(chatReachable()).toBe(false)
  })
})

describe("the chat opened by hand while narrow", () => {
  it("opens and closes on the key, and sits beside the content once there is room", async () => {
    await renderAll()
    resize(800)
    await toggle()
    expect(chatReachable()).toBe(true)
    await toggle()
    expect(chatReachable()).toBe(false)
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
    await toggle()
    resize(1200)
    expect(chatReachable()).toBe(true)
    expect(useLayoutStore.getState().floating.chat).toBe(false)
    expect(screen.queryByRole("button", { name: /(show|hide) chat/i })).toBeNull()
  })

  it("opens and closes on its button", async () => {
    await renderAll()
    resize(800)
    await userEvent.click(screen.getByRole("button", { name: "Show chat" }))
    expect(chatReachable()).toBe(true)
    await userEvent.click(screen.getByRole("button", { name: "Hide chat" }))
    expect(chatReachable()).toBe(false)
  })

  it("opens a chat the user had hidden", async () => {
    await renderAll()
    resize(1600)
    await toggle()
    resize(800)
    await toggle()
    expect(chatReachable()).toBe(true)
    expect(useLayoutStore.getState().frame.chatHidden).toBe(false)
  })

  it("keeps the draft and the column through closing, floating and returning", async () => {
    await renderAll()
    resize(1600)
    const field = screen.getByRole("textbox", { name: "Message" })
    const card = chat()
    // Not typed, as with no layout in jsdom the panel group takes every pointer for its handle.
    fireEvent.change(field, { target: { value: "draft" } })
    resize(800)
    await toggle()
    resize(1600)
    expect(screen.getByRole("textbox", { name: "Message" })).toBe(field)
    expect(field).toHaveValue("draft")
    expect(chat()).toBe(card)
  })

  it("opens and focuses the field on the composer shortcut", async () => {
    await renderAll()
    resize(800)
    await userEvent.keyboard("{Shift>}{Escape}{/Shift}")
    expect(chatReachable()).toBe(true)
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message" })).toHaveFocus())
  })
})

describe("a project with a chat and nothing else", () => {
  it("keeps the chat", async () => {
    await renderShell()
    resize(800)
    expect(chatReachable()).toBe(true)
  })
})
