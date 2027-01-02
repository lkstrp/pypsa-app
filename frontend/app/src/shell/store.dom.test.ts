import { beforeEach, describe, expect, it } from "vitest"
import { ME } from "@/test/query-harness"
import { parseShellState, RECENTS_CAP, useShellStore, VIEW_IDS } from "./store"
import { bindUser } from "@/lib/user-storage"

const store = () => useShellStore.getState()

beforeEach(() => {
  useShellStore.setState(useShellStore.getInitialState())
  localStorage.clear()
  bindUser(ME.id)
})

describe("visitProject", () => {
  it("puts the project first and caps at the recents cap", () => {
    expect(RECENTS_CAP).toBe(5)
    for (const id of ["p1", "p2", "p3", "p4", "p5", "p6", "p7"]) store().visitProject(id)
    expect(store().recentProjects).toEqual(["p7", "p6", "p5", "p4", "p3"])
  })

  it("revisiting does not duplicate", () => {
    store().visitProject("p1")
    store().visitProject("p2")
    store().visitProject("p1")
    expect(store().recentProjects).toEqual(["p1", "p2"])
  })

  it("visiting the head is a no-op", () => {
    store().visitProject("p1")
    const before = store()
    store().visitProject("p1")
    expect(store()).toBe(before)
  })
})

describe("palette open flag", () => {
  it("defaults to closed", () => {
    expect(store().paletteOpen).toBe(false)
  })

  it("sets, and stays out of storage", () => {
    store().setPaletteOpen(true)
    expect(store().paletteOpen).toBe(true)
    store().visitProject("p1")
    expect(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state).not.toHaveProperty(
      "paletteOpen",
    )
  })
})

describe("persistence", () => {
  const rehydrateWith = async (payload: unknown) => {
    useShellStore.setState(useShellStore.getInitialState())
    localStorage.setItem(`pypsa-sidebar:${ME.id}`, JSON.stringify({ state: payload, version: 0 }))
    await useShellStore.persist.rehydrate()
  }

  it("writes the recents under the user's pypsa-sidebar key and no actions", () => {
    store().visitProject("p1")
    expect(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state).toEqual({
      recentProjects: ["p1"],
      views: {},
      lastViews: {},
    })
  })

  it("restores what it wrote", async () => {
    store().visitProject("p1")
    await rehydrateWith(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state)
    expect(store().recentProjects).toEqual(["p1"])
    expect(typeof store().visitProject).toBe("function")
  })

  it("ignores the retired sidebar fields and malformed recents", async () => {
    await rehydrateWith({
      desktopExpanded: false,
      foldedKinds: ["run"],
      foldedGroups: { a: true },
      pins: { A: { network: ["n1"] } },
      recentProjects: ["p3", 7, "p3", "p4", "p5", "p6", "p7", "p8"],
    })
    for (const gone of ["desktopExpanded", "foldedKinds", "foldedGroups", "pins"]) {
      expect(store()).not.toHaveProperty(gone)
    }
    expect(store().recentProjects).toEqual(["p3", "p4", "p5", "p6", "p7"])
  })

  it("falls back to defaults for non-record input", () => {
    for (const bad of ["x", null, 7, ["a"]]) {
      expect(parseShellState(bad)).toEqual({ recentProjects: [], views: {}, lastViews: {} })
    }
  })
})

describe("views", () => {
  const rehydrate = async (payload: unknown) => {
    useShellStore.setState(useShellStore.getInitialState())
    localStorage.setItem(`pypsa-sidebar:${ME.id}`, JSON.stringify({ state: payload, version: 0 }))
    await useShellStore.persist.rehydrate()
  }

  it("starts with none open", () => {
    expect(store().views).toEqual({})
    expect(store().lastViews).toEqual({})
    expect(store().drawerOpen).toBe(false)
  })

  it("remembers a different view per project after a rehydrate", async () => {
    store().openView("p1", "chats")
    store().openView("p2", "explorer")
    await rehydrate(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state)
    expect(store().views).toEqual({ p1: "chats", p2: "explorer" })
  })

  it("replaces a project's view and closes it", () => {
    store().openView("p1", "chats")
    store().openView("p1", "explorer")
    expect(store().views).toEqual({ p1: "explorer" })
    store().closeView("p1")
    expect(store().views).toEqual({})
  })

  it("remembers the last view past a close and a rehydrate", async () => {
    store().openView("p1", "explorer")
    store().closeView("p1")
    await rehydrate(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state)
    expect(store().lastViews).toEqual({ p1: "explorer" })
    expect(store().views).toEqual({})
  })

  it("remembers a view picked in the drawer and leaves the desktop's closed", () => {
    store().openDrawer("p1", "explorer")
    expect(store().drawerOpen).toBe(true)
    expect(store().lastViews).toEqual({ p1: "explorer" })
    expect(store().views).toEqual({})
    store().closeDrawer()
    store().openDrawer("p1")
    expect(store().drawerOpen).toBe(true)
    expect(store().lastViews).toEqual({ p1: "explorer" })
  })

  it("keeps the drawer out of storage", () => {
    store().openDrawer("p1", "chats")
    expect(JSON.parse(localStorage.getItem(`pypsa-sidebar:${ME.id}`)!).state).not.toHaveProperty(
      "drawerOpen",
    )
  })

  it("drops unknown last views", async () => {
    await rehydrate({ lastViews: { p1: "chats", p2: "library" } })
    expect(store().lastViews).toEqual({ p1: "chats" })
  })

  it.each(VIEW_IDS)("keeps a stored %s view", (id) => {
    expect(parseShellState({ views: { p1: id } }).views).toEqual({ p1: id })
  })

  it("drops unknown ids and malformed records", async () => {
    await rehydrate({ views: { p1: "chats", p2: "library", p3: 4 } })
    expect(store().views).toEqual({ p1: "chats" })
    for (const bad of [["chats"], "chats", null]) {
      await rehydrate({ views: bad })
      expect(store().views).toEqual({})
    }
  })
})

describe("paletteTarget", () => {
  it("is set by openPaletteFor and cleared when the palette closes", () => {
    store().openPaletteFor("p2")
    expect(store().paletteOpen).toBe(true)
    expect(store().paletteTarget).toBe("p2")
    store().setPaletteOpen(false)
    expect(store().paletteTarget).toBeNull()
  })

  it("a plain open keeps no target", () => {
    store().setPaletteOpen(true)
    expect(store().paletteTarget).toBeNull()
  })
})
