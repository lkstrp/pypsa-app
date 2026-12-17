/** On stage: the layout mini map and every open surface listed under its pane. */
import { screen, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { focusedRef, refOf, useLayoutStore } from "@/workspace"
import { refKey } from "@/workspace/layout/model"
import { seedTabs, stageKeys } from "@/workspace/layout/test-support"
import { renderApp, stubFetch } from "@/test/query-harness"
import { LayoutMiniMap } from "./LayoutMiniMap"
import { OnStage } from "./OnStage"

const P = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
const home = { kind: "home", projectId: P } as const
const library = { kind: "library", projectId: P } as const
const activity = { kind: "activity", projectId: P } as const

/** Home and Library in pane 1, Activity split to the right in pane 2. */
function seedTwoPanes() {
  seedTabs([home, library, activity])
  const store = useLayoutStore.getState()
  const pane = store.projects[P].history.present.root
  if (pane?.type !== "pane") throw new Error("expected one pane")
  store.split(refOf(activity), pane.id, "right")
}

const openPopover = async () => {
  renderApp(<OnStage />, { stub: stubFetch() })
  await userEvent.click(screen.getByRole("button", { name: "On stage" }))
  return screen.findByRole("dialog")
}

beforeEach(() => seedTwoPanes())

describe("OnStage", () => {
  it("lists the surfaces under their pane with a mini map of the layout", async () => {
    const popover = await openPopover()

    const pane1 = within(popover).getByRole("group", { name: "Pane 1" })
    expect(within(pane1).getByRole("button", { name: "Home" })).toBeInTheDocument()
    expect(within(pane1).getByRole("button", { name: "Library" })).toBeInTheDocument()
    const pane2 = within(popover).getByRole("group", { name: "Pane 2" })
    expect(within(pane2).getByRole("button", { name: "Activity" })).toBeInTheDocument()
    expect(popover.querySelectorAll("[data-pane]")).toHaveLength(2)
  })

  it("activates a clicked surface and makes its pane the target", async () => {
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Activity" }))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(activity))

    await userEvent.click(within(popover).getByRole("button", { name: "Library" }))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(library))
  })

  it("brings the stage back over the mobile chat when a surface is picked", async () => {
    useLayoutStore.setState((s) => ({ frame: { ...s.frame, mobileView: "chat" } }))
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Activity" }))
    expect(useLayoutStore.getState().frame.mobileView).toBe("editor")
  })

  it("closes a surface from its row", async () => {
    const popover = await openPopover()
    await userEvent.click(within(popover).getByRole("button", { name: "Close Library" }))
    expect(stageKeys(P)).not.toContain(refKey(refOf(library)))
    expect(stageKeys(P)).toHaveLength(2)
  })
})

describe("LayoutMiniMap", () => {
  it("renders one box per pane and outlines the target", () => {
    const layout = useLayoutStore.getState().projects[P].history.present
    const target = useLayoutStore.getState().projects[P].history.present.root
    if (target?.type !== "split") throw new Error("expected a split")
    const { container } = renderApp(
      <LayoutMiniMap layout={layout} targetId={target.children[1].node.id} />,
      {
        stub: stubFetch(),
      },
    )
    const boxes = container.querySelectorAll("[data-pane]")
    expect(boxes).toHaveLength(2)
    expect(container.querySelectorAll("[data-target]")).toHaveLength(1)
    expect(boxes[1]).toHaveAttribute("data-target")
  })
})
