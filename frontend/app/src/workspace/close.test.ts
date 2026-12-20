/**
 * The close doors are what stand between a stray middle-click and edits that exist
 * nowhere but memory. Their whole contract is the branch: close straight through
 * when nothing would be lost, raise a confirm when something would.
 */
import { beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { clearDirty, markDirty, isDirtyKey, removeProject } from "./close"
import type { TabDescriptor } from "./kinds"
import { refKey } from "./layout/model"
import { refOf, useLayoutStore } from "./layout/store"
import { resetLayoutStore, stageKeys } from "./layout/test-support"
import {
  closeAssistantSurfaces,
  closeOtherSurfaces,
  closeSurface,
  redoLayout,
  undoLayout,
  type PillSurface,
} from "./stage/close"
import { openTab } from "./actions"

const REPORT_DESC: TabDescriptor = { kind: "report", reportId: "r1", projectId: "p1" }
const KEPT_DESC: TabDescriptor = { kind: "network", path: "n1", projectId: "p1" }
const REPORT = refKey(refOf(REPORT_DESC))
/** The tab a closeOthers keeps, standing in for "some other clean tab". */
const KEPT = refKey(refOf(KEPT_DESC))

const surface = (desc: TabDescriptor): PillSurface => ({ ref: refOf(desc), desc })

beforeEach(() => {
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("p1")
  useDialogStore.setState({ open: null })
})

describe("closeSurface", () => {
  it("closes a clean tab without a word", () => {
    openTab(REPORT_DESC)
    closeSurface(surface(REPORT_DESC))

    expect(stageKeys()).not.toContain(REPORT)
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("leaves a dirty tab open and asks instead", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    closeSurface(surface(REPORT_DESC))

    // Still open: the confirm decides, not the guard.
    expect(stageKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "close",
      tabs: [{ key: REPORT, desc: { kind: "report", reportId: "r1" } }],
    })
  })

  it("the request's discard closes the tab and drops its dirty key", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    closeSurface(surface(REPORT_DESC))
    const request = useDialogStore.getState().open
    if (request?.kind !== "discard-tab") throw new Error("expected discard-tab")
    request.discard()

    expect(stageKeys()).not.toContain(REPORT)
    expect(isDirtyKey(REPORT)).toBe(false)
  })
})

describe("a compare tab", () => {
  const COMPARE_DESC: TabDescriptor = {
    kind: "compare",
    projectId: "p1",
    a: REPORT_DESC,
    b: { kind: "run", runId: "run1", projectId: "p1" },
  }

  it("keeps a dirty mark on a half and asks before closing", () => {
    openTab(COMPARE_DESC)
    markDirty(REPORT_DESC)
    expect(isDirtyKey(REPORT)).toBe(true)

    closeSurface(surface(COMPARE_DESC))
    expect(stageKeys()).toContain(refKey(refOf(COMPARE_DESC)))
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "close",
      tabs: [{ key: REPORT, desc: { kind: "report", reportId: "r1" } }],
    })
  })

  it("asks before an undo takes the compare with a dirty half off the stage", () => {
    openTab(COMPARE_DESC)
    markDirty(REPORT_DESC)
    undoLayout()

    expect(stageKeys()).toContain(refKey(refOf(COMPARE_DESC)))
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
  })

  it("closes a dirty tab without asking while a compare still shows it", () => {
    openTab(REPORT_DESC)
    openTab(COMPARE_DESC)
    markDirty(REPORT_DESC)
    closeSurface(surface(REPORT_DESC))

    expect(stageKeys()).not.toContain(REPORT)
    expect(useDialogStore.getState().open).toBeNull()
    expect(isDirtyKey(REPORT)).toBe(true)
  })

  it("closes a compare without asking while its dirty half is open as a tab", () => {
    openTab(REPORT_DESC)
    openTab(COMPARE_DESC)
    markDirty(REPORT_DESC)
    closeSurface(surface(COMPARE_DESC))

    expect(stageKeys()).not.toContain(refKey(refOf(COMPARE_DESC)))
    expect(useDialogStore.getState().open).toBeNull()
    expect(isDirtyKey(REPORT)).toBe(true)
  })
})

describe("closeOtherSurfaces", () => {
  it("closes the others when none of them hold anything", () => {
    openTab(REPORT_DESC)
    openTab(KEPT_DESC)
    closeOtherSurfaces(refOf(KEPT_DESC), [surface(REPORT_DESC)])

    expect(stageKeys()).toEqual([KEPT])
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("asks when one of the tabs it would close is dirty", () => {
    openTab(REPORT_DESC)
    openTab(KEPT_DESC)
    markDirty(REPORT_DESC)
    closeOtherSurfaces(refOf(KEPT_DESC), [surface(REPORT_DESC)])

    expect(stageKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "closeOthers",
      tabs: [{ key: REPORT }],
    })
  })

  it("ignores dirtiness in the tab being kept", () => {
    openTab(REPORT_DESC)
    openTab(KEPT_DESC)
    // The kept tab keeps its edits, so there is nothing to warn about.
    markDirty(KEPT_DESC)
    closeOtherSurfaces(refOf(KEPT_DESC), [surface(REPORT_DESC)])

    expect(useDialogStore.getState().open).toBeNull()
    expect(stageKeys()).toEqual([KEPT])
  })
})

describe("closeAssistantSurfaces", () => {
  it("asks in its own mode when a placed tab is dirty", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    closeAssistantSurfaces("p1", [surface(REPORT_DESC)])

    expect(stageKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({
      kind: "discard-tab",
      mode: "closeAssistant",
      tabs: [{ key: REPORT }],
    })
  })
})

describe("undo and redo", () => {
  it("undo a clean open straight through", () => {
    openTab(REPORT_DESC)
    undoLayout()

    expect(stageKeys()).toEqual([])
    expect(useDialogStore.getState().open).toBeNull()
  })

  it("ask before an undo closes a dirty tab, and undo once confirmed", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    undoLayout()

    expect(stageKeys()).toContain(REPORT)
    const request = useDialogStore.getState().open
    expect(request).toMatchObject({
      kind: "discard-tab",
      mode: "replace",
      tabs: [{ key: REPORT, desc: { kind: "report", reportId: "r1" } }],
    })
    if (request?.kind !== "discard-tab") throw new Error("expected discard-tab")
    request.discard()
    expect(stageKeys()).toEqual([])
  })

  it("ask before a redo closes a dirty tab", () => {
    openTab(REPORT_DESC)
    useLayoutStore.getState().close(refOf(REPORT_DESC))
    useLayoutStore.getState().undo()
    markDirty(REPORT_DESC)
    redoLayout()

    expect(stageKeys()).toContain(REPORT)
    expect(useDialogStore.getState().open).toMatchObject({ kind: "discard-tab", mode: "replace" })
  })
})

describe("dirty marks", () => {
  it("land in the descriptor's project after a switch away from it", () => {
    openTab(REPORT_DESC)
    useLayoutStore.getState().setActiveProject("p2")
    markDirty(REPORT_DESC)
    useLayoutStore.getState().setActiveProject("p1")

    expect(isDirtyKey(REPORT)).toBe(true)
  })

  it("clear in the descriptor's project after a switch away from it", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    useLayoutStore.getState().setActiveProject("p2")
    clearDirty(REPORT_DESC)
    useLayoutStore.getState().setActiveProject("p1")

    expect(isDirtyKey(REPORT)).toBe(false)
  })
})

describe("removeProject", () => {
  it("never asks, even for a dirty tab", () => {
    openTab(REPORT_DESC)
    markDirty(REPORT_DESC)
    removeProject("p1")

    expect(useDialogStore.getState().open).toBeNull()
    expect(isDirtyKey(REPORT)).toBe(false)
  })
})
