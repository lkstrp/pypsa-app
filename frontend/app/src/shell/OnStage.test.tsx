/** On stage: every open surface listed under its group. */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { focusedRef, refOf, useLayoutStore } from "@/workspace"
import { refKey } from "@/workspace/layout/model"
import { seedTabs, stageKeys } from "@/workspace/layout/test-support"
import { renderApp, stubFetch } from "@/test/query-harness"
import { groupTitles } from "./group-title"
import { OnStage } from "./OnStage"

const P = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const home = { kind: "home", projectId: P } as const
const library = { kind: "library", projectId: P } as const
const activity = { kind: "activity", projectId: P } as const

/** Home and Project in group 1, Runs in group 2. */
function seedTwoGroups() {
  seedTabs([home, library, activity])
  useLayoutStore.getState().newGroup(refOf(activity), "right", null)
}

const openPopover = async () => {
  renderApp(<OnStage />, { stub: stubFetch() })
  await userEvent.click(screen.getByRole("button", { name: "On stage" }))
  return screen.findByRole("dialog")
}

beforeEach(() => seedTwoGroups())

describe("OnStage", () => {
  it("lists the surfaces under their group", async () => {
    const popover = await openPopover()

    const group1 = within(popover).getByRole("group", { name: "Group 1" })
    expect(within(group1).getByRole("button", { name: "Home" })).toBeInTheDocument()
    expect(within(group1).getByRole("button", { name: "Project" })).toBeInTheDocument()
    const group2 = within(popover).getByRole("group", { name: "Group 2" })
    expect(within(group2).getByRole("button", { name: "Runs" })).toBeInTheDocument()
  })

  it("counts groups and surfaces and names each group by its position", async () => {
    const popover = await openPopover()
    expect(within(popover).getByText("2 groups · 3 surfaces")).toBeInTheDocument()
    expect(
      within(within(popover).getByRole("group", { name: "Group 1" })).getByText(/^Left/),
    ).toBeInTheDocument()
    expect(
      within(within(popover).getByRole("group", { name: "Group 2" })).getByText(/^Right/),
    ).toBeInTheDocument()
  })

  it("activates a clicked surface and makes its group the target", async () => {
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Runs" }))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(activity))

    await userEvent.click(within(popover).getByRole("button", { name: "Project" }))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(library))
  })

  it("brings the stage back over the mobile chat when a surface is picked", async () => {
    useLayoutStore.setState((s) => ({ frame: { ...s.frame, mobileView: "chat" } }))
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Runs" }))
    expect(useLayoutStore.getState().frame.mobileView).toBe("editor")
  })

  it("closes a surface from its row", async () => {
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Close Project" }))
    expect(stageKeys(P)).not.toContain(refKey(refOf(library)))
    expect(stageKeys(P)).toHaveLength(2)
  })
})

describe("groupTitles", () => {
  it("names a lone group Stage, a pair Left and Right, three Left, Middle and Right", () => {
    expect(groupTitles(1)).toEqual(["Stage"])
    expect(groupTitles(2)).toEqual(["Left", "Right"])
    expect(groupTitles(3)).toEqual(["Left", "Middle", "Right"])
  })
})
