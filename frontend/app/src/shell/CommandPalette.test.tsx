/**
 * Covers the palette's user-facing contract. Ctrl+K opens it, typing
 * fuzzy-filters the command list, arrows plus Enter run the highlighted
 * command and close the dialog, and a hopeless query shows the empty state.
 */
import type { ReactNode } from "react"
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useLocation } from "react-router"
import type { MapListItem } from "@/lib/api/types"
import { useDialogStore } from "@/lib/stores/dialogs"
import { focusedRef, refOf, usePickingLit, useLayoutStore } from "@/workspace"
import { resetLayoutStore, seedTabs, stageKeys } from "@/workspace/layout/test-support"
import { useThemeStore } from "@/lib/theme"
import {
  EMPTY_CONTENTS,
  LIST_META,
  ME,
  PROJECT,
  RUN,
  renderApp,
  routeProject,
  stubFetch,
} from "@/test/query-harness"
const mobile = vi.hoisted(() => ({ value: false }))
vi.mock("@/lib/hooks/use-mobile", () => ({
  useIsMobile: () => mobile.value,
  isMobileViewport: () => mobile.value,
}))
import * as commandsModule from "./commands"
import { ShortcutHost } from "@/lib/shortcuts/dispatch"
import { formatBinding, UNBOUND } from "@/lib/shortcuts/registry"
import { useShortcutStore } from "@/lib/shortcuts/store"
import { CommandPalette } from "./CommandPalette"
import { useShellStore } from "./store"

const setup = () => {
  const http = stubFetch()
  http.route("/api/v1/projects/", { data: [], meta: LIST_META })
  renderApp(
    <>
      <ShortcutHost />
      <CommandPalette />
    </>,
    { stub: http },
  )
  return http
}

const projectList = (id: string, role: "owner" | "editor" | "viewer") => ({
  data: [
    {
      id,
      name: "Alpha",
      effective_role: role,
      instance_visible: false,
      via_admin: false,
      path_missing: false,
      name_is_default: false,
      created_at: "2026-01-01T00:00:00Z",
      updated_at: "2026-01-01T00:00:00Z",
    },
  ],
  meta: { total: 1, offset: 0, limit: 100, count: 1 },
})

const runImportNetwork = async () => {
  const user = userEvent.setup()
  await user.keyboard("{Control>}k{/Control}")
  await user.type(screen.getByPlaceholderText(/search commands/i), "Import network")
  await user.click(await screen.findByRole("option", { name: "Import network" }))
}

vi.mock("./commands", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./commands")>()
  return { ...actual, groupedCommands: vi.fn(actual.groupedCommands) }
})

beforeEach(() => {
  useShellStore.setState({ paletteOpen: false })
  useThemeStore.setState({ theme: "system", isDark: false })
  useDialogStore.setState({ open: null })
})

afterEach(() => {
  mobile.value = false
  resetLayoutStore()
  useLayoutStore.setState({ activeProjectId: null })
})

describe("CommandPalette", () => {
  it("opens on Ctrl+K and closes on a second Ctrl+K", async () => {
    const user = userEvent.setup()
    setup()
    expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByPlaceholderText(/search commands/i)).toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument(),
    )
  })

  it("has its heading on the page only while open", async () => {
    setup()
    expect(screen.queryByRole("heading", { name: "Command Palette" })).not.toBeInTheDocument()
    await userEvent.setup().keyboard("{Control>}k{/Control}")
    expect(screen.getByRole("heading", { name: "Command Palette" })).toBeInTheDocument()
  })

  it("shows an entry's key as the user has rebound it", async () => {
    const user = userEvent.setup()
    useShortcutStore.getState().setBinding(ME.id, "shortcuts.list", "Mod+Shift+L")
    setup()
    await user.keyboard("{Control>}k{/Control}")
    const option = await screen.findByRole("option", { name: /Show keyboard shortcuts/ })
    expect(within(option).getByText(formatBinding("Mod+Shift+L"))).toBeInTheDocument()
    useShortcutStore.setState({ overrides: {} })
  })

  it("lists no sidebar toggle", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await screen.findByPlaceholderText(/search commands/i)
    expect(screen.queryByRole("option", { name: /sidebar/i })).not.toBeInTheDocument()
  })

  it("closes on Escape", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.keyboard("{Escape}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument(),
    )
  })

  it("fuzzy-filters commands as the user types", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(screen.getByRole("option", { name: "Import network" })).toBeInTheDocument()
    await user.type(screen.getByPlaceholderText(/search commands/i), "thm lgh")
    expect(screen.getByRole("option", { name: "Theme: light" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "Import network" })).not.toBeInTheDocument()
  })

  it("runs the arrow-selected command on Enter and closes", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/search commands/i), "theme:")
    // Equal scores keep declaration order (Light, Dark, System), so one step down is Dark.
    await user.keyboard("{ArrowDown}{Enter}")
    expect(useThemeStore.getState().theme).toBe("dark")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument(),
    )
  })

  it("opens as a dialog on desktop and on mobile", async () => {
    for (const isMobile of [false, true]) {
      mobile.value = isMobile
      const user = userEvent.setup()
      const http = stubFetch()
      http.route("/api/v1/projects/", { data: [], meta: LIST_META })
      const { unmount } = renderApp(
        <>
          <ShortcutHost />
          <CommandPalette />
        </>,
        { stub: http },
      )
      await user.keyboard("{Control>}k{/Control}")
      expect(await screen.findByRole("dialog")).toBeInTheDocument()
      unmount()
      useShellStore.getState().setPaletteOpen(false)
    }
  })

  it("names what it searches in its placeholder", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    const input = await screen.findByPlaceholderText(/search commands/i)
    expect(input).toHaveAttribute("placeholder", "Search commands, networks, reports and chats…")
  })

  it("names what Enter does in a footer that goes away when nothing matches", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    const footer = await waitFor(() => {
      const el = document.querySelector("[data-slot=command-footer]")
      expect(el).not.toBeNull()
      return el as HTMLElement
    })
    expect(footer).toHaveTextContent("↵ open in new group")
    expect(footer).toHaveTextContent("shortcuts")
    await user.type(screen.getByPlaceholderText(/search commands/i), "theme:")
    await waitFor(() => expect(footer).toHaveTextContent("↵ Run command"))
    await user.type(screen.getByPlaceholderText(/search commands/i), "zzzzqqqq")
    expect(screen.getByText("No results found.")).toBeInTheDocument()
    expect(document.querySelector("[data-slot=command-footer]")).toBeNull()
  })

  it("drops the shortcut-list hint from the footer when that key is unbound", async () => {
    const user = userEvent.setup()
    useShortcutStore.getState().setBinding(ME.id, "shortcuts.list", UNBOUND)
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await screen.findByRole("option", { name: /Show keyboard shortcuts/ })
    const footer = document.querySelector("[data-slot=command-footer]")
    expect(footer).toHaveTextContent("open in new group")
    expect(footer).not.toHaveTextContent("shortcuts")
    useShortcutStore.setState({ overrides: {} })
  })

  it("shows the empty state when nothing matches", async () => {
    const user = userEvent.setup()
    setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/search commands/i), "zzzzqqqq")
    expect(screen.getByText("No results found.")).toBeInTheDocument()
    expect(screen.queryByRole("option")).not.toBeInTheDocument()
  })
})

describe("Import network project scoping", () => {
  it("omits the active project when the caller can only view it, since the upload would only 403", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "viewer"))
    routeProject(http, { ...PROJECT, id: "p1" })
    useLayoutStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({
      kind: "upload-network",
      projectId: undefined,
    })
  })

  it("names the active project when the caller can edit it", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    routeProject(http, { ...PROJECT, id: "p1" })
    useLayoutStore.setState({ activeProjectId: "p1" })

    await runImportNetwork()

    expect(useDialogStore.getState().open).toEqual({
      kind: "upload-network",
      projectId: "p1",
    })
  })
})

describe("Chat sessions in the palette", () => {
  it("surfaces a session of the active project as an Open chat entry", async () => {
    const http = setup()
    http.route("/api/v1/projects/", projectList("p1", "editor"))
    routeProject(http, { ...PROJECT, id: "p1" })
    http.route("/api/v1/projects/p1/contents", {
      ...EMPTY_CONTENTS,
      sessions: [
        {
          id: "s1",
          name: "Grid tweaks",
          node_models: {},
          project_id: "p1",
          updated_at: "2026-01-01T00:00:00Z",
        },
      ],
    })
    useLayoutStore.setState({ activeProjectId: "p1" })

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await user.type(screen.getByPlaceholderText(/search commands/i), "Grid tweaks")

    expect(await screen.findByRole("option", { name: "Grid tweaks" })).toBeInTheDocument()
  })
})

function Path() {
  return <div data-testid="path">{useLocation().pathname}</div>
}

const REF = { created_at: "2026-01-01T00:00:00Z" }

const runRow = (id: string, projectId: string, configfile: string) => ({
  ...RUN,
  id,
  project_id: projectId,
  configfile,
})

/** Serves project A's contents and runs, plus another project's rows on the global endpoints. */
const setupScoped = (extra?: ReactNode) => {
  const http = stubFetch()
  http.route("/api/v1/projects/", projectList("A", "editor"))
  const maps: MapListItem[] = [
    {
      id: "ma",
      name: "Alpha map",
      project_id: "A",
      layer_count: 0,
      updated_at: "2026-01-01T00:00:00",
    },
  ]
  http.route("/api/v1/maps/", () => maps)
  http.route("/api/v1/projects/A/contents", {
    ...EMPTY_CONTENTS,
    reports: [
      {
        id: "ra",
        name: "Alpha summary",
        slug: "alpha-summary",
        network_paths: [],
        updated_at: REF.created_at,
        ...REF,
      },
    ],
    sessions: [
      {
        id: "sa",
        name: "Alpha chat",
        node_models: {},
        project_id: "A",
        updated_at: "2026-01-01T00:00:00Z",
      },
    ],
  })
  http.route("/api/v1/projects/B/networks", {
    data: [
      {
        path: "networks/nb.record",
        name: "Beta grid",
        state: "ready",
        origin: "upload",
        version: "v1",
      },
    ],
  })
  http.route("/api/v1/projects/A/networks", {
    data: [
      {
        path: "networks/na.record",
        name: "Alpha grid",
        state: "ready",
        origin: "upload",
        version: "v1",
      },
    ],
  })
  http.route("/api/v1/runs/", (req) => {
    const mine = req.url.includes("%22A%22") || req.url.includes('"A"')
    const rows = mine
      ? Array.from({ length: 60 }, (_, i) =>
          runRow(`run${i + 1}`, "A", `config/alpha-${i + 1}.yaml`),
        )
      : [runRow("runb", "B", "config/beta.yaml")]
    return {
      data: rows,
      meta: { ...LIST_META, total: rows.length, count: rows.length },
    }
  })
  renderApp(
    <>
      <ShortcutHost />
      <CommandPalette />
      <Path />
      {extra}
    </>,
    { stub: http, auth: { version: { runs_enabled: true } } },
  )
  return http
}

const search = async (text: string) => {
  const user = userEvent.setup()
  await user.keyboard("{Control>}k{/Control}")
  await user.type(screen.getByPlaceholderText(/search commands/i), text)
  return user
}

describe("Project-scoped palette", () => {
  it("finds the open project's network, report, run and session", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    await search("Alpha")
    expect(await screen.findByRole("option", { name: "Alpha grid" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "Alpha summary" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "Alpha chat" })).toBeInTheDocument()
    expect(await screen.findByRole("option", { name: "alpha-1.yaml" })).toBeInTheDocument()
  })

  it("reaches every run of the project, past the old 50-run cap", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    await search("alpha-60.yaml")
    expect(await screen.findByRole("option", { name: "alpha-60.yaml" })).toBeInTheDocument()
  })

  it("never lists another project's networks or runs", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    await search("Beta")
    await screen.findByText("No results found.")
    expect(screen.queryByRole("option", { name: "Beta grid" })).not.toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "beta.yaml" })).not.toBeInTheDocument()
  })

  it("offers projects and static commands, but no project entries, with no project open", async () => {
    setupScoped()

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(await screen.findByRole("option", { name: "Alpha" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "Settings" })).toBeInTheDocument()
    for (const name of ["Alpha grid", "Beta grid", "Alpha summary", "Alpha chat", "beta.yaml"]) {
      expect(screen.queryByRole("option", { name })).not.toBeInTheDocument()
    }
  })

  it("navigates to /projects/new from the New project command", async () => {
    setupScoped()

    const user = await search("New project")
    await user.click(await screen.findByRole("option", { name: "New project" }))
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/projects\/new$/)
  })

  it("opens the Settings dialog in place from the Settings command", async () => {
    setupScoped()

    const user = await search("Settings")
    await user.click(await screen.findByRole("option", { name: "Settings" }))
    expect(useDialogStore.getState().open).toEqual({
      kind: "settings",
      section: undefined,
    })
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/)
  })

  it("opens a picked report as a tab in the active project", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    const user = await search("Alpha summary")
    await user.click(await screen.findByRole("option", { name: "Alpha summary" }))
    await waitFor(() => expect(stageKeys()).toEqual(["report:ra"]))
    expect(screen.getByTestId("path")).toHaveTextContent(/^\/$/)
  })

  it("names the open action in the footer after arrowing to a report", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    const user = await search("Alpha")
    const report = await screen.findByRole("option", { name: "Alpha summary" })
    const footer = () => document.querySelector("[data-slot=command-footer]")
    await waitFor(() => expect(report).toHaveAttribute("data-highlighted"))

    await user.keyboard("{ArrowDown}")
    await waitFor(() => expect(report).not.toHaveAttribute("data-highlighted"))
    expect(footer()).not.toHaveTextContent("↵ Open report")

    await user.keyboard("{ArrowUp}")
    await waitFor(() => expect(report).toHaveAttribute("data-highlighted"))
    expect(footer()).toHaveTextContent("↵ Open report")
  })

  it("groups entities as Open report, Open network, Open run, Open map, Open chat", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })

    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await screen.findByRole("option", { name: "alpha-1.yaml" })
    const headings = Array.from(
      document.querySelectorAll("[data-slot=command-group-heading]"),
      (e) => e.textContent,
    ).filter((t) => t?.startsWith("Open "))
    expect(headings).toEqual(["Open report", "Open network", "Open run", "Open map", "Open chat"])
  })

  it("keeps the list across re-renders and refreshes it on a layout-store change", async () => {
    setupScoped()
    useLayoutStore.setState({ activeProjectId: "A" })
    const spy = vi.mocked(commandsModule.groupedCommands)

    const user = await search("Alpha")
    await screen.findByRole("option", { name: "Alpha summary" })
    const built = spy.mock.calls.length
    await user.type(screen.getByPlaceholderText(/search commands/i), " grid")
    expect(spy.mock.calls.length).toBe(built)

    await user.click(await screen.findByRole("option", { name: "Alpha grid" }))
    await waitFor(() => expect(spy.mock.calls.length).toBeGreaterThan(built))
  })
})

describe("Command bar", () => {
  const home = { kind: "home", projectId: "A" } as const
  const activity = { kind: "activity", projectId: "A" } as const
  const groups = () => useLayoutStore.getState().projects.A.history.present.groups
  const keysIn = (i: number) => groups()[i].tabs.map((t) => `${t.ref.kind}:${t.ref.id}`)
  /** Home in group 1, Activity in group 2, group 2 the default target. */
  const seedTwoGroups = () => {
    seedTabs([home, activity])
    const store = useLayoutStore.getState()
    store.newGroup({ kind: "activity", id: "" }, "right", null)
  }
  const openBar = async () => {
    const user = userEvent.setup()
    await user.click(screen.getByRole("button", { name: /type a command or search/i }))
    await screen.findByPlaceholderText(/search commands/i)
    return user
  }

  it("names the bar by its text and toggles the palette on Ctrl+K", async () => {
    setupScoped()
    const bar = screen.getByRole("button", { name: "Type a command or search…" })
    expect(bar).toHaveTextContent("Type a command or search…")
    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    expect(await screen.findByPlaceholderText(/search commands/i)).toBeInTheDocument()
    await user.keyboard("{Control>}k{/Control}")
    await waitFor(() =>
      expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument(),
    )
  })

  it("shows the field with its shortcut hint and opens the list on a click", async () => {
    setupScoped()
    expect(screen.getByRole("button", { name: /type a command or search/i })).toHaveTextContent(
      /k/i,
    )
    await openBar()
    expect(screen.getByRole("option", { name: "Settings" })).toBeInTheDocument()
  })

  it("announces the dialog it opens and whether it is open", async () => {
    setupScoped()
    const bar = screen.getByRole("button", { name: /type a command or search/i })
    expect(bar).toHaveAttribute("aria-haspopup", "dialog")
    expect(bar).toHaveAttribute("aria-expanded", "false")
    await openBar()
    expect(bar).toHaveAttribute("aria-expanded", "true")
  })

  it("lists the open surfaces first on an empty query", async () => {
    setupScoped()
    seedTabs([home, activity])
    await openBar()
    await screen.findByRole("option", { name: "Settings" })
    const groups = document.querySelectorAll<HTMLElement>("[data-slot=command-group]")
    expect(within(groups[0]).getByText("On stage")).toBeInTheDocument()
    expect(within(groups[0]).getAllByRole("option")).toHaveLength(2)
    expect(document.querySelector("[data-slot=command-footer]")).toHaveTextContent("↵ Go to tab")
  })

  it("activates an open surface from On stage and targets its group", async () => {
    setupScoped()
    seedTwoGroups()
    useLayoutStore.getState().focusGroup("g2")
    const user = await openBar()
    await screen.findByRole("option", { name: "Settings" })
    const stage = document.querySelector<HTMLElement>("[data-slot=command-group]")!
    await user.click(within(stage).getByRole("option", { name: "Home" }))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(home))
    expect(screen.queryByPlaceholderText(/search commands/i)).not.toBeInTheDocument()
  })

  it("brings the stage back over the mobile chat when On stage picks a surface", async () => {
    setupScoped()
    seedTabs([home])
    useLayoutStore.setState((s) => ({
      frame: { ...s.frame, mobileView: "chat" },
    }))
    const user = await openBar()
    await screen.findByRole("option", { name: "Settings" })
    const stage = document.querySelector<HTMLElement>("[data-slot=command-group]")!
    await user.click(within(stage).getByRole("option", { name: "Home" }))
    expect(useLayoutStore.getState().frame.mobileView).toBe("editor")
  })

  it("opens in the target group on Enter", async () => {
    setupScoped()
    seedTwoGroups()
    const user = await openBar()
    await user.type(screen.getByPlaceholderText(/search commands/i), "Alpha summary")
    await screen.findByRole("option", { name: "Alpha summary" })
    await user.keyboard("{Enter}")
    await waitFor(() => expect(stageKeys()).toContain("report:ra"))
    expect(groups()).toHaveLength(2)
    expect(keysIn(1)).toContain("report:ra")
  })

  it("opens beside the target group on Mod+Enter", async () => {
    setupScoped()
    seedTabs([home])
    const user = await openBar()
    await user.type(screen.getByPlaceholderText(/search commands/i), "Alpha summary")
    await screen.findByRole("option", { name: "Alpha summary" })
    await user.keyboard("{Control>}{Enter}{/Control}")
    await waitFor(() => expect(groups()).toHaveLength(2))
    expect(keysIn(1)).toEqual(["report:ra"])
  })

  it("opens beside on Alt+click", async () => {
    setupScoped()
    seedTabs([home])
    const user = await openBar()
    await user.type(screen.getByPlaceholderText(/search commands/i), "Alpha summary")
    await user.keyboard("{Alt>}")
    await user.click(await screen.findByRole("option", { name: "Alpha summary" }))
    await user.keyboard("{/Alt}")
    await waitFor(() => expect(groups()).toHaveLength(2))
  })

  it("lights the target group while the bar is open", async () => {
    seedTabs([home])
    const groupId = groups()[0].id
    const Probe = () => <div data-testid="lit">{String(usePickingLit(groupId))}</div>
    setupScoped(<Probe />)
    expect(screen.getByTestId("lit")).toHaveTextContent("false")
    useShellStore.getState().setPaletteOpen(true)
    await waitFor(() => expect(screen.getByTestId("lit")).toHaveTextContent("true"))
    useShellStore.getState().setPaletteOpen(false)
    await waitFor(() => expect(screen.getByTestId("lit")).toHaveTextContent("false"))
  })

  it("scopes opens to the group whose plus opened it", async () => {
    setupScoped()
    seedTwoGroups()
    useShellStore.getState().openPaletteFor(groups()[0].id)
    const user = userEvent.setup()
    await user.type(await screen.findByPlaceholderText(/search commands/i), "Alpha summary")
    await user.click(await screen.findByRole("option", { name: "Alpha summary" }))
    await waitFor(() => expect(stageKeys()).toContain("report:ra"))
    expect(keysIn(0)).toContain("report:ra")
  })

  it("opens Project and Runs as surfaces and Home as a tab", async () => {
    setupScoped().route("/api/v1/reports/ra", {
      id: "ra",
      name: "Alpha summary",
      slug: "alpha-summary",
      project_id: "A",
      markdown: "",
      effective_role: "editor",
      ...REF,
      updated_at: REF.created_at,
    })
    seedTabs([{ kind: "report", reportId: "ra", projectId: "A" }])
    for (const [name, key] of [
      ["Open Project", "library:"],
      ["Open Runs", "activity:"],
      ["Home", "home:"],
    ]) {
      const user = await openBar()
      await user.type(screen.getByPlaceholderText(/search commands/i), name)
      await user.click(await screen.findByRole("option", { name }))
      await waitFor(() => expect(stageKeys()).toContain(key))
    }
    expect(groups()).toHaveLength(1)
    expect(keysIn(0)).toEqual(["report:ra", "library:", "activity:", "home:"])
  })
})

describe("Focused tab actions", () => {
  const report = { kind: "report", reportId: "ra", projectId: "A" } as const
  const network = { kind: "network", path: "networks/na.record", projectId: "A" } as const
  const openBar = async () => {
    const user = userEvent.setup()
    await user.keyboard("{Control>}k{/Control}")
    await screen.findByPlaceholderText(/search commands/i)
    return user
  }

  const routeReport = (http: ReturnType<typeof setupScoped>) =>
    http.route("/api/v1/reports/ra", {
      id: "ra",
      name: "Alpha summary",
      slug: "alpha-summary",
      project_id: "A",
      markdown: "",
      effective_role: "editor",
      ...REF,
      updated_at: REF.created_at,
    })

  it("lists the focused report's actions in an Actions group after On stage", async () => {
    routeReport(setupScoped())
    seedTabs([report, network])
    await openBar()
    await screen.findByRole("option", { name: "Delete" })
    const groups = [...document.querySelectorAll<HTMLElement>("[data-slot=command-group]")]
    expect(within(groups[0]).getByText("On stage")).toBeInTheDocument()
    expect(within(groups[1]).getByText("Actions")).toBeInTheDocument()
    expect(
      within(groups[1])
        .getAllByRole("option")
        .map((o) => o.textContent),
    ).toEqual(["Rename", "Delete", expect.stringContaining("Toggle inspector")])
  })

  it("opens the inspector from Toggle inspector", async () => {
    routeReport(setupScoped())
    seedTabs([report])
    const user = await openBar()
    await user.click(await screen.findByRole("option", { name: /Toggle inspector/ }))
    expect(useLayoutStore.getState().projects.A.viewState[`report:ra`]?.inspector).toBe(true)
  })

  it("lists Show Map and Show Tables for a network on Results, and Show Map switches the section", async () => {
    setupScoped()
    seedTabs([network])
    const user = await openBar()
    expect(await screen.findByRole("option", { name: "Show Map" })).toBeInTheDocument()
    expect(screen.getByRole("option", { name: "Show Tables" })).toBeInTheDocument()
    expect(screen.queryByRole("option", { name: "Show Results" })).not.toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /Toggle inspector/ })).not.toBeInTheDocument()
    await user.click(screen.getByRole("option", { name: "Show Map" }))
    expect(
      useLayoutStore.getState().projects.A.viewState["network:networks/na.record"].fields,
    ).toMatchObject({
      section: "map",
    })
  })

  it("lists nothing tab-tied without a focused tab", async () => {
    setupScoped()
    seedTabs([])
    useLayoutStore.setState({ activeProjectId: "A" })
    await openBar()
    await screen.findByRole("option", { name: "Settings" })
    expect(screen.queryByText("Actions")).not.toBeInTheDocument()
    expect(screen.queryByRole("option", { name: /^Show (?!keyboard)/ })).not.toBeInTheDocument()
  })

  it("no longer lists the global View: Map command", async () => {
    setupScoped()
    seedTabs([network])
    await openBar()
    await screen.findByRole("option", { name: "Settings" })
    expect(screen.queryByRole("option", { name: "View: Map" })).not.toBeInTheDocument()
  })
})
