/** Two users of one browser: what the first leaves behind is theirs alone, and there when they return. */
import { renderHook } from "@testing-library/react"
import { expect, it, vi } from "vitest"
import type { LayoutPart } from "@/lib/api/types"

const PLACED = { kind: "network", id: "n1" } as const
const PART: LayoutPart = {
  type: "layout",
  layout: { type: "pane", active: 0, tabs: [PLACED] },
  adds: [{ surface: PLACED, slot: "main", anchor: null }],
}

/** The app's modules as a page load for `user` gives them. */
async function documentOf(user: string) {
  vi.resetModules()
  const { useLayoutStore } = await import("@/workspace/layout/store")
  const { layoutCallbacks, turnLedger, watchSession } =
    await import("@/workspace/assistant-layout/controller")
  const { useShellStore } = await import("@/shell/store")
  const { useActiveSessions } = await import("@/features/assistant/sessions")
  const { markDraftSent, useDraftSent } = await import("@/features/feedback/sent-drafts")
  const { bindUser } = await import("@/lib/user-storage")
  bindUser(user)
  // The chooser is a lazy chunk, so its store is created after the bind.
  const { useFileChooserStore } = await import("@/features/projects/file-chooser")

  return {
    work: () => {
      useLayoutStore.getState().setActiveProject("p1")
      useLayoutStore.getState().open({ kind: "run", runId: "r1", projectId: "p1" })
      watchSession("s1")
      layoutCallbacks("p1", "s1").onLayoutPart("m1", PART)
      useShellStore.getState().visitProject("p1")
      useActiveSessions.getState().setActiveSession("p1", "s1")
      useFileChooserStore.getState().setLastDir("/home/ada")
      markDraftSent("d1")
    },
    seen: () => ({
      tabs: Object.values(useLayoutStore.getState().projects).flatMap((p) =>
        p.history.present.groups.flatMap((g) => g.tabs.map((t) => t.ref.id)),
      ),
      stepsApplied: turnLedger("s1", "m1")?.applied ?? null,
      recentProjects: useShellStore.getState().recentProjects,
      chats: useActiveSessions.getState().activeSessions,
      lastDir: useFileChooserStore.getState().lastDir,
      draftSent: renderHook(() => useDraftSent("d1")).result.current,
    }),
  }
}

it("shows a second user nothing of the first, who finds their own work again", async () => {
  const first = await documentOf("u1")
  first.work()
  const left = first.seen()
  expect(left).toEqual({
    tabs: ["r1", "n1"],
    stepsApplied: 1,
    recentProjects: ["p1"],
    chats: { p1: "s1" },
    lastDir: "/home/ada",
    draftSent: true,
  })

  expect((await documentOf("u2")).seen()).toEqual({
    tabs: [],
    stepsApplied: null,
    recentProjects: [],
    chats: {},
    lastDir: undefined,
    draftSent: false,
  })

  expect((await documentOf("u1")).seen()).toEqual(left)
})

it("neither shows nor keeps a workspace stored before storage was per user", async () => {
  ;(await documentOf("u1")).work()
  localStorage.setItem("pypsa-layout", localStorage.getItem("pypsa-layout:u1")!)
  const dead = ["pypsa-workspace", "pypsa-workspace-layout", "pypsa-editor-tabs"]
  for (const key of dead) localStorage.setItem(key, "{}")

  expect((await documentOf("u2")).seen().tabs).toEqual([])
  expect(localStorage.getItem("pypsa-layout")).toBeNull()
  expect(dead.filter((key) => localStorage.getItem(key) !== null)).toEqual([])
})
