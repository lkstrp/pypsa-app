/**
 * groupedCommands decides what the palette offers. Its two guarantees — that a
 * command the context forbids never appears, and that groups come out in
 * declaration order — are stated only in a comment, and getting either wrong
 * shows the user an action the server will refuse.
 */
import { reportDoc } from "@/test/fixtures/documents"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { stubFetch, testQueryClient, type FetchStub } from "@/test/query-harness"
import { useDialogStore } from "@/lib/stores/dialogs"
import { DEFAULT_FRAME, focusedGroup, useLayoutStore, type TabActionCtx } from "@/workspace"
import { KINDS } from "@/workspace/kinds"
import { resetLayoutStore, seedTabs, stageKeys } from "@/workspace/layout/test-support"
import { activeSlice } from "@/workspace/layout/store"
import {
  commands,
  groupedCommands,
  entityCommands,
  projectCommands,
  sessionCommands,
  tabCommands,
  TAB_ACTIONS,
  type CommandCtx,
  enterActionLabel,
} from "./commands"
import { LIBRARY_KINDS } from "@/features/library"
import { useShellStore } from "./store"

const MAP = { kind: "map", mapId: "m1", projectId: "p1" } as const
const MAP_REF = { kind: "map", id: "m1" }
const groupsNow = () => activeSlice(useLayoutStore.getState())!.history.present.groups

const explorerKind = (id: string) => LIBRARY_KINDS.find((k) => k.id === id)!

const ids = (groups: [string, { id: string }[]][]) =>
  groups.flatMap(([, cs]) => cs.map((c) => c.id))
const navigate = () => {}
/** Every gate open, so a command missing from this list is one that is gated. */
const FULL: CommandCtx = {
  runsEnabled: true,
  canAdminister: true,
  inWorkspace: true,
  hasComposer: true,
  localFiles: true,
  navigate,
  selectSession: () => {},
  queryClient: testQueryClient(),
}

describe("groupedCommands", () => {
  afterEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })

  it("groups in declaration order, each group appearing once", () => {
    const names = groupedCommands(FULL).map(([name]) => name)
    expect(names).toEqual([...new Set(names)])

    const declared: string[] = []
    for (const c of commands) if (!declared.includes(c.group)) declared.push(c.group)
    expect(names).toEqual(declared.filter((g) => names.includes(g)))
  })

  it("keeps commands in declaration order inside their group", () => {
    const create = groupedCommands(FULL).find(([name]) => name === "Create")?.[1] ?? []
    expect(create.map((c) => c.id)).toEqual(
      commands.filter((c) => c.group === "Create").map((c) => c.id),
    )
  })

  it("offers the write commands to a signed-in user", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.network")
  })

  it("offers no navigation to the withdrawn runs list, runs live in the explorer", () => {
    expect(commands.find((c) => c.id === "nav.runs")).toBeUndefined()
  })

  it("offers no manual run creation — the assistant starts runs", () => {
    expect(ids(groupedCommands(FULL))).not.toContain("create.run")
  })

  it("offers no navigation to the withdrawn reports, assistant and networks pages", () => {
    const all = ids(groupedCommands(FULL))
    expect(all).not.toContain("nav.reports")
    expect(all).not.toContain("nav.assistant")
    expect(all).not.toContain("nav.networks")
  })

  it("offers Open project only in local mode, where the register endpoint exists", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.open")
    expect(ids(groupedCommands({ ...FULL, localFiles: false }))).not.toContain("create.open")
  })

  it("navigates to projects instead of a bare workspace", () => {
    const all = ids(groupedCommands(FULL))
    expect(all).toContain("nav.projects")
    expect(all).not.toContain("nav.workspace")
  })

  it("replaces the history entry when Settings is opened from within Settings", () => {
    const settings = commands.find((c) => c.id === "nav.settings")!
    const navigate = vi.fn()
    settings.run({ ...FULL, navigate, onSettings: true })
    expect(navigate).toHaveBeenCalledWith("/settings", { replace: true })
  })

  it("lists New project first in Create and navigates to the new-project route", () => {
    const create = groupedCommands(FULL).find(([name]) => name === "Create")?.[1] ?? []
    expect(create[0]).toMatchObject({
      id: "create.project",
      label: "New project",
    })
    const navigate = vi.fn()
    create[0].run({ ...FULL, navigate })
    expect(navigate).toHaveBeenCalledWith("/projects/new")
  })

  it("disables editor and view commands outside a project workspace", () => {
    const outside = ids(groupedCommands({ ...FULL, inWorkspace: false }))
    for (const id of ["editor.close", "editor.newGroup"]) {
      expect(outside).not.toContain(id)
    }
  })

  it("offers Focus composer only where a composer is mounted", () => {
    expect(ids(groupedCommands(FULL))).toContain("composer.focus")
    expect(ids(groupedCommands({ ...FULL, hasComposer: false }))).not.toContain("composer.focus")
  })

  it("offers no sidebar or explorer toggle", () => {
    expect(commands.find((c) => c.id === "panel.sidebar")).toBeUndefined()
    expect(commands.find((c) => c.id === "panel.explorer")).toBeUndefined()
    expect(commands.some((c) => /sidebar|toggle explorer/i.test(c.label))).toBe(false)
  })

  it("sends no text to the assistant; only the chat toggle addresses it", () => {
    const addressing = commands.filter((c) => /assistant|ask|prompt/i.test(`${c.id} ${c.label}`))
    expect(addressing).toEqual([])
  })

  it("offers Home, the Explorer and Chats in a workspace only", () => {
    const names = ["nav.home", "view.explorer", "view.chats"]
    expect(ids(groupedCommands(FULL))).toEqual(expect.arrayContaining(names))
    const outside = ids(groupedCommands({ ...FULL, inWorkspace: false }))
    for (const id of names) expect(outside).not.toContain(id)
  })

  it("lists dynamic groups before the static ones", () => {
    const dynamic = [{ id: "x", label: "X", group: "Open x", run: () => {} }]
    expect(groupedCommands(FULL, dynamic)[0][0]).toBe("Open x")
  })

  it("offers no runs pane toggle", () => {
    expect(commands.find((c) => c.id === "panel.runs")).toBeUndefined()
  })

  it("lists no panel.chat toggle, in a workspace with or without tabs", () => {
    useLayoutStore.getState().setActiveProject("p1")
    expect(ids(groupedCommands(FULL))).not.toContain("panel.chat")

    useLayoutStore.getState().open({ kind: "network", path: "n1", projectId: "p1" })
    const all = ids(groupedCommands(FULL))
    expect(all).not.toContain("panel.chat")
  })

  it("appends dynamic commands into their group", () => {
    const dynamic = entityCommands(
      explorerKind("network"),
      [{ path: "n1", name: "Grid", state: "ready" }],
      "p1",
    )
    const all = ids(groupedCommands(FULL, dynamic))
    for (const cmd of dynamic) expect(all).toContain(cmd.id)
  })
})

/**
 * A report exists only inside a project, so the command is offered only where
 * there is one to create it into, and the project is part of the create itself.
 */
describe("create.report", () => {
  let fetchStub: FetchStub
  const create = commands.find((c) => c.id === "create.report")!
  const queryClient = testQueryClient()

  /** Run the command, returning the routes it navigated to. */
  const run = (ctx: Partial<CommandCtx> = {}) => {
    const routes: string[] = []
    create.run({
      navigate: (to) => routes.push(to),
      selectSession: () => {},
      queryClient,
      ...ctx,
    })
    return routes
  }

  beforeEach(() => {
    fetchStub = stubFetch()
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })

  afterEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
    vi.unstubAllGlobals()
  })

  it("is offered only inside a project workspace", () => {
    expect(ids(groupedCommands(FULL))).toContain("create.report")
    expect(ids(groupedCommands({ ...FULL, inWorkspace: false }))).not.toContain("create.report")
  })

  it("names the active project in the create, then opens the report as a tab", async () => {
    useLayoutStore.getState().setActiveProject("p1")
    fetchStub.reply(reportDoc({ id: "r1", project_id: "p1" }))

    const routes = run({ inWorkspace: true })

    await vi.waitFor(() => expect(stageKeys()).toEqual(["report:r1"]))
    expect(fetchStub.requests.map((r) => r.method)).toEqual(["POST"])
    expect(fetchStub.last()).toMatchObject({
      path: "/api/v1/projects/p1/documents",
      body: { kind: "report", name: "New report" },
    })
    expect(routes).toEqual([])
  })

  it("opens no tab when the create is refused", async () => {
    useLayoutStore.getState().setActiveProject("p1")
    fetchStub.reply({ detail: "nope" }, 403)

    const routes = run({ inWorkspace: true })

    await vi.waitFor(() => expect(fetchStub.requests).toHaveLength(1))
    expect(stageKeys()).toHaveLength(0)
    expect(routes).toEqual([])
  })
})

describe("dynamic command builders", () => {
  beforeEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
    useLayoutStore.getState().setActiveProject("p1")
  })
  afterEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })
  const openKeys = () => stageKeys()

  it("labels a network by name and skips one that cannot open", () => {
    const built = entityCommands(
      explorerKind("network"),
      [
        { path: "a.record", name: "Grid", state: "ready" },
        { path: "b.nc", name: "Pending", state: "converting" },
        { path: "c.nc", name: "Broken", state: "failed" },
      ],
      "p1",
    )
    expect(built.map((c) => c.label)).toEqual(["Grid"])
    expect(built[0].group).toBe("Open network")
  })

  it("opens a network as a tab in the project without navigating", () => {
    const [cmd] = entityCommands(
      explorerKind("network"),
      [{ path: "n1", name: "Grid", state: "ready" }],
      "p1",
    )
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["network:n1"])
    expect(routes).toEqual([])
  })

  it("opens into the group the palette is scoped to", () => {
    const [cmd] = entityCommands(
      explorerKind("network"),
      [{ path: "n1", name: "Grid", state: "ready" }],
      "p1",
    )
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
    useLayoutStore.getState().newGroup(MAP_REF, "right", null, MAP)
    cmd.run({ ...FULL, groupId: "g2" })
    expect(
      groupsNow()
        .find((g) => g.id === "g2")
        ?.tabs.map((t) => t.ref.id),
    ).toContain("n1")
  })

  const home = () => commands.find((c) => c.id === "nav.home")!
  const twoGroups = () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
    useLayoutStore.getState().newGroup(MAP_REF, "right", null, MAP)
  }
  const groupOfHome = () => groupsNow().find((g) => g.tabs.some((t) => t.ref.kind === "home"))

  it("opens Home into the group the palette is scoped to", () => {
    twoGroups()
    expect(focusedGroup(useLayoutStore.getState())?.id).toBe("g2")
    home().run({ ...FULL, groupId: "g1" })
    expect(groupOfHome()?.id).toBe("g1")
  })

  it("opens Home in a new group beside the target with the beside modifier", () => {
    twoGroups()
    home().run({ ...FULL, beside: true })
    expect(groupsNow()).toHaveLength(3)
    expect(groupOfHome()?.tabs).toHaveLength(1)
  })

  const landed = (kind: string) => {
    const f = focusedGroup(useLayoutStore.getState())
    return f?.tabs[f.active]?.ref.kind === kind
  }

  it("opens beside into the focused group at 3 groups when the cap is 3", () => {
    twoGroups()
    useLayoutStore.getState().newGroup({ kind: "network", id: "n1" }, "right", null)
    expect(groupsNow()).toHaveLength(3)
    home().run({ ...FULL, beside: true })
    expect(groupsNow()).toHaveLength(3)
    expect(groupOfHome()?.id).toBe(focusedGroup(useLayoutStore.getState())?.id)
    expect(landed("home")).toBe(true)
  })

  it("opens beside into the focused group at 2 groups when the cap is 2", () => {
    twoGroups()
    useLayoutStore.getState().setMaxGroups(2)
    home().run({ ...FULL, beside: true })
    expect(groupsNow()).toHaveLength(2)
    expect(groupOfHome()?.id).toBe(focusedGroup(useLayoutStore.getState())?.id)
    expect(landed("home")).toBe(true)
  })

  it("shows and focuses a surface already on stage when beside is refused at the cap", () => {
    twoGroups()
    useLayoutStore.getState().setMaxGroups(2)
    useLayoutStore.getState().focusGroup("g2")
    const open = commands.find((c) => c.id === "nav.home")!
    open.run(FULL)
    useLayoutStore.getState().focusGroup("g2")
    useLayoutStore.getState().activate(MAP_REF)
    open.run({ ...FULL, beside: true })
    expect(groupsNow()).toHaveLength(2)
    expect(
      focusedGroup(useLayoutStore.getState())?.tabs[focusedGroup(useLayoutStore.getState())!.active]
        .ref.kind,
    ).toBe("home")
  })

  const newGroupCmd = () => commands.find((c) => c.id === "editor.newGroup")!

  it("offers Open in new group with the shortcut, and moves the focused tab into a group on its right", () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
    useLayoutStore.getState().open({ kind: "report", reportId: "r2", projectId: "p1" })
    const cmd = newGroupCmd()
    expect(cmd).toMatchObject({
      label: "Open in new group",
      shortcutId: "group.new",
    })
    expect(cmd.enabled?.(FULL)).toBe(true)
    cmd.run(FULL)
    expect(groupsNow().map((g) => g.tabs.map((t) => t.ref.id))).toEqual([["r1"], ["r2"]])
  })

  it("disables Open in new group at the cap", () => {
    twoGroups()
    useLayoutStore.getState().newGroup({ kind: "home", id: "" }, "right", null, {
      kind: "home",
      projectId: "p1",
    })
    useLayoutStore.getState().open({ kind: "report", reportId: "r9", projectId: "p1" })
    expect(groupsNow()).toHaveLength(3)
    expect(newGroupCmd().enabled?.(FULL)).toBe(false)
  })

  it("opens the Explorer from a single-tab group at the cap", () => {
    useShellStore.setState(useShellStore.getInitialState())
    twoGroups()
    useLayoutStore.getState().newGroup({ kind: "home", id: "" }, "right", null, {
      kind: "home",
      projectId: "p1",
    })
    expect(groupsNow()).toHaveLength(3)
    expect(newGroupCmd().enabled?.(FULL)).toBe(true)
    newGroupCmd().run(FULL)
    expect(useShellStore.getState().views.p1).toBe("explorer")
    expect(groupsNow()).toHaveLength(3)
  })

  it("opens one project per entry at its workspace route", () => {
    const built = projectCommands([
      { id: "p1", name: "Alpha" },
      { id: "p2", name: "Beta" },
    ])
    expect(built.map((c) => c.label)).toEqual(["Alpha", "Beta"])
    const routes: string[] = []
    for (const cmd of built) cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(routes).toEqual(["/projects/p1", "/projects/p2"])
  })

  it("gives every command a distinct id so the palette can key on it", () => {
    const built = [
      ...entityCommands(
        explorerKind("network"),
        [
          { path: "a", name: "A", state: "ready" },
          { path: "b", name: "B", state: "ready" },
        ],
        "p1",
      ),
      ...entityCommands(
        explorerKind("report"),
        [
          {
            id: "r1",
            name: "R",
            network_paths: [],
            updated_at: "2026-01-01T00:00:00Z",
          },
        ],
        "p1",
      ),
      ...entityCommands(explorerKind("run"), [{ id: "r1", workflow: "wf" }], "p1"),
      ...projectCommands([{ id: "p1", name: "P" }]),
    ]
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
  })

  it("labels a run by runLabel: config basename, falling back to the repo name", () => {
    const [withConfig, withoutConfig] = entityCommands(
      explorerKind("run"),
      [
        {
          id: "r1",
          workflow: "https://github.com/org/wf.git",
          configfile: "config/test.yaml",
        },
        {
          id: "r2",
          workflow: "https://github.com/org/wf.git",
          configfile: null,
        },
      ],
      "p1",
    )
    expect(withConfig?.label).toBe("test.yaml")
    expect(withoutConfig?.label).toBe("wf")
  })

  it("opens a report as a tab without navigating, grouped as Open report", () => {
    const [cmd] = entityCommands(
      explorerKind("report"),
      [
        {
          id: "rp1",
          name: "Summary",
          network_paths: [],
          updated_at: "2026-01-01T00:00:00Z",
        },
      ],
      "p1",
    )
    expect(cmd.id).toBe("report.rp1")
    expect(cmd.label).toBe("Summary")
    expect(cmd.group).toBe("Open report")
    expect(cmd.icon).toBe(explorerKind("report").Icon)
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["report:rp1"])
    expect(routes).toEqual([])
  })

  it("opens a run as a tab without navigating", () => {
    const [cmd] = entityCommands(explorerKind("run"), [{ id: "r1", workflow: "wf" }], "p1")
    const routes: string[] = []
    cmd.run({ ...FULL, navigate: (to) => routes.push(to) })
    expect(openKeys()).toEqual(["run:r1"])
    expect(routes).toEqual([])
  })
})

describe("chat.toggle", () => {
  afterEach(() => useLayoutStore.setState({ frame: { ...DEFAULT_FRAME }, chatOnly: false }))
  const cmd = () => commands.find((c) => c.id === "chat.toggle")!

  it("lists its shortcut in View", () => {
    expect(cmd().label).toBe("Toggle chat")
    expect(cmd().group).toBe("View")
    expect(cmd().shortcutId).toBe("chat.toggle")
  })

  it("runs the toggle in the workspace and is disabled in chat-only or outside it", () => {
    expect(cmd().enabled!(FULL)).toBe(true)
    cmd().run(FULL)
    expect(useLayoutStore.getState().frame.chatHidden).toBe(true)
    expect(cmd().enabled!({ ...FULL, inWorkspace: false })).toBe(false)
    useLayoutStore.setState({ chatOnly: true })
    expect(cmd().enabled!(FULL)).toBe(false)
  })

  // Below md the frame ignores chatHidden, so a toggle there would only flip the saved desktop state.
  it("is disabled on a phone", () => {
    expect(cmd().enabled!({ ...FULL, isMobile: true })).toBe(false)
  })
})

describe("shortcut commands", () => {
  afterEach(() => {
    resetLayoutStore()
    useLayoutStore.setState({ activeProjectId: null })
  })
  const byId = (id: string) => commands.find((c) => c.id === id)!

  it("bind each command to its shortcut", () => {
    const bound = {
      "chat.new": "chat.new",
      "composer.focus": "composer.focus",
      "tab.prev": "tab.prev",
      "tab.next": "tab.next",
      "layout.undo": "layout.undo",
      "layout.redo": "layout.redo",
      "shortcuts.list": "shortcuts.list",
      "editor.close": "tab.close",
    }
    for (const [id, shortcutId] of Object.entries(bound)) {
      expect(byId(id)?.shortcutId, id).toBe(shortcutId)
    }
  })

  it("gates the tab commands on a group with two tabs", () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
    expect(byId("tab.next").enabled!(FULL)).toBe(false)
    useLayoutStore.getState().open({ kind: "report", reportId: "r2", projectId: "p1" })
    expect(byId("tab.next").enabled!(FULL)).toBe(true)
    expect(byId("tab.next").enabled!({ ...FULL, inWorkspace: false })).toBe(false)
    byId("tab.prev").run(FULL)
    expect(groupsNow()[0].active).toBe(0)
  })

  it("offers undo and redo layout only when there is something to step to", () => {
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    expect(byId("layout.undo").enabled!(FULL)).toBe(false)
    useLayoutStore.getState().open({ kind: "report", reportId: "r1", projectId: "p1" })
    expect(byId("layout.undo").enabled!(FULL)).toBe(true)
    expect(byId("layout.redo").enabled!(FULL)).toBe(false)
    byId("layout.undo").run(FULL)
    expect(byId("layout.redo").enabled!(FULL)).toBe(true)
  })

  it("offers New chat in a workspace to an editor only and the shortcut list anywhere", () => {
    const editor = { ...FULL, canEditActiveProject: true }
    expect(byId("chat.new").enabled!(editor)).toBe(true)
    expect(byId("chat.new").enabled!({ ...editor, inWorkspace: false })).toBe(false)
    expect(byId("chat.new").enabled!({ ...editor, canEditActiveProject: false })).toBe(false)
    expect(byId("shortcuts.list").enabled).toBeUndefined()
  })

  it("opens the shortcut list dialog from its palette command", () => {
    byId("shortcuts.list").run(FULL)
    expect(useDialogStore.getState().open).toEqual({ kind: "shortcuts" })
    useDialogStore.setState({ open: null })
  })
})

describe("sessionCommands", () => {
  afterEach(() => {
    useLayoutStore.setState({ frame: { ...DEFAULT_FRAME } })
  })

  it("labels a session by its name, grouped as Open chat", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    expect(cmd.label).toBe("First chat")
    expect(cmd.group).toBe("Open chat")
  })

  it("gives every session command a distinct id", () => {
    const built = sessionCommands(
      [
        { id: "s1", name: "First chat" },
        { id: "s2", name: "Second chat" },
      ],
      "p1",
    )
    expect(new Set(built.map((c) => c.id)).size).toBe(built.length)
    expect(built.map((c) => c.id)).toEqual(["chat.s1", "chat.s2"])
  })

  it("selects the session and brings the assistant forward without navigating", () => {
    const [cmd] = sessionCommands([{ id: "s1", name: "First chat" }], "p1")
    useLayoutStore.setState({
      frame: { ...DEFAULT_FRAME, mobileView: "editor" },
    })
    const routes: string[] = []
    const selected: [string, string][] = []

    cmd.run({
      ...FULL,
      navigate: (to) => routes.push(to),
      selectSession: (p, s) => selected.push([p, s]),
    })

    expect(selected).toEqual([["p1", "s1"]])
    expect(useLayoutStore.getState().frame.mobileView).toBe("chat")
    expect(routes).toEqual([])
  })
})

describe("tabCommands", () => {
  const REPORT = { kind: "report", reportId: "r1", projectId: "p1" } as const
  const NETWORK = {
    kind: "network",
    path: "n1.record",
    projectId: "p1",
  } as const
  const RUN = { kind: "run", runId: "j1", projectId: "p1" } as const
  const tabCtx = (over: Partial<TabActionCtx> = {}): TabActionCtx => ({
    projectId: "p1",
    canEdit: true,
    open: () => {},
    startRename: () => {},
    queryClient: testQueryClient(),
    item: undefined,
    ...over,
  })
  const labels = (cs: { label: string }[]) => cs.map((c) => c.label)

  afterEach(() => {
    resetLayoutStore()
    useLayoutStore.setState({ activeProjectId: null })
  })

  it("lists nothing without a focused tab", () => {
    expect(tabCommands(null, tabCtx())).toEqual([])
  })

  it("gives a focused report Rename, Delete and Toggle inspector under Actions", () => {
    seedTabs([REPORT])
    const item = { id: "r1", name: "Summary" } as never
    const cs = tabCommands(REPORT, tabCtx({ item }))
    expect(labels(cs)).toEqual(["Rename", "Delete", "Toggle inspector"])
    expect(cs.every((c) => c.group === TAB_ACTIONS)).toBe(true)
    expect(cs.map((c) => c.id)).toEqual(["tab.report.rename", "tab.report.delete", "tab.inspector"])
    expect(cs[2].shortcutId).toBe("inspector.toggle")
  })

  it("starts a tab rename from Rename", () => {
    seedTabs([REPORT])
    const startRename = vi.fn()
    tabCommands(REPORT, tabCtx({ startRename }))[0].run(FULL)
    expect(startRename).toHaveBeenCalledWith({
      kind: "report",
      key: "r1",
      where: "tab",
    })
  })

  it("omits Delete while the row is not loaded", () => {
    seedTabs([REPORT])
    expect(labels(tabCommands(REPORT, tabCtx()))).toEqual(["Rename", "Toggle inspector"])
  })

  it("gives a viewer no Rename or Delete", () => {
    seedTabs([REPORT])
    const cs = tabCommands(
      REPORT,
      tabCtx({ canEdit: false, item: { id: "r1", name: "S" } as never }),
    )
    expect(labels(cs)).toEqual(["Toggle inspector"])
  })

  it("hides Toggle inspector on mobile", () => {
    seedTabs([REPORT])
    const toggle = tabCommands(REPORT, tabCtx()).find((c) => c.id === "tab.inspector")!
    expect(toggle.enabled?.({ ...FULL, isMobile: true })).toBe(false)
    expect(toggle.enabled?.(FULL)).toBe(true)
  })

  it("gives a kind with no inspector no Toggle inspector", () => {
    seedTabs([NETWORK])
    expect(tabCommands(NETWORK, tabCtx()).map((c) => c.id)).toEqual([
      "tab.section.map",
      "tab.section.tables",
    ])
  })

  it("offers Show for every section but the current one", () => {
    seedTabs([NETWORK], { fields: { section: "map" }, scratch: {} })
    expect(labels(tabCommands(NETWORK, tabCtx()))).toEqual(["Show Results", "Show Tables"])
  })

  it("offers every run section while the run is not loaded", () => {
    seedTabs([RUN])
    expect(labels(tabCommands(RUN, tabCtx()))).toEqual(
      KINDS.run.sections.map((s) => `Show ${s.label}`),
    )
  })

  it("lists Cancel run only while the run is not terminal", () => {
    seedTabs([RUN])
    const run = (status: string) =>
      labels(tabCommands(RUN, tabCtx({ item: { id: "j1", status, workflow: "w" } as never })))
    expect(run("RUNNING")).toContain("Cancel run")
    expect(run("COMPLETED")).not.toContain("Cancel run")
    expect(run("COMPLETED")).toContain("Delete")
  })

  it("no longer carries the global view commands", () => {
    const views = commands.map((c) => c.id).filter((id) => id.startsWith("view."))
    expect(views.filter((id) => id !== "view.chat").sort()).toEqual(["view.chats", "view.explorer"])
    expect(commands.find((c) => c.id === "view.map")).toBeUndefined()
  })
})

describe("enterActionLabel", () => {
  it("names what Enter does for each group", () => {
    expect(enterActionLabel("On stage")).toBe("Go to tab")
    expect(enterActionLabel("Open report")).toBe("Open report")
    expect(enterActionLabel("Open chat")).toBe("Open chat")
    expect(enterActionLabel("Open project")).toBe("Open project")
    expect(enterActionLabel("Compare with…")).toBe("Compare")
    for (const g of ["Actions", "Create", "Navigation", "View", "Editor", "Chat", "Help", "Theme"])
      expect(enterActionLabel(g)).toBe("Run command")
  })
})

describe("the view commands", () => {
  const command = (id: string) => commands.find((c) => c.id === id)!

  beforeEach(() => {
    useShellStore.setState(useShellStore.getInitialState())
    resetLayoutStore()
    useLayoutStore.getState().setActiveProject("p1")
    seedTabs([MAP])
  })

  afterEach(() => {
    useLayoutStore.setState({ projects: {}, activeProjectId: null })
  })

  it.each([
    ["view.explorer", "Open Explorer", "explorer"],
    ["view.chats", "Open Chats", "chats"],
  ] as const)("%s opens its view and leaves the stage alone", (id, label, view) => {
    const before = stageKeys()
    expect(command(id)).toMatchObject({ label, group: "View" })
    expect(command(id).enabled!(FULL)).toBe(true)
    command(id).run(FULL)
    expect(useShellStore.getState().views.p1).toBe(view)
    expect(useShellStore.getState().sheetView).toBeNull()
    expect(stageKeys()).toEqual(before)
  })

  it.each([
    ["view.explorer", "explorer"],
    ["view.chats", "chats"],
  ] as const)("%s opens the sheet below md", (id, view) => {
    command(id).run({ ...FULL, isMobile: true })
    expect(useShellStore.getState().sheetView).toBe(view)
    expect(useShellStore.getState().views).toEqual({})
  })

  it("is offered inside a project alone", () => {
    expect(command("view.explorer").enabled!({ ...FULL, inWorkspace: false })).toBe(false)
  })
})
