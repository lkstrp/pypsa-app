/** `ChartRefCard`: a link to the figure's tab, section and item, shown on the stage by a plain click. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { ChartRefPart } from "@/lib/api/types"
import { renderApp } from "@/test/query-harness"
import { useHighlight } from "@/workspace/highlight"
import { activeSlice, focusedRef, refOf, tabHref, useLayoutStore } from "@/workspace"
import { refKey } from "@/workspace/layout/model"
import { ChartRefCard } from "./ChartRefCard"

const PART: ChartRefPart = {
  type: "chart-ref",
  project_id: "p1",
  address: { surface: "network:results/networks/base.record", section: "results", item: "e1" },
  title: "Capacity",
  gist: "What is built",
}
const NET = { kind: "network", projectId: "p1", path: "results/networks/base.record" } as const
const fieldsOf = (d: Parameters<typeof refOf>[0]) =>
  activeSlice(useLayoutStore.getState())?.viewState[refKey(refOf(d))]?.fields

beforeEach(() => {
  localStorage.clear()
  useLayoutStore.setState(useLayoutStore.getInitialState(), true)
  useLayoutStore.getState().setActiveProject("p1")
  useHighlight.setState({ key: null })
})

describe("ChartRefCard", () => {
  it("links to the network tab on Results at the item", () => {
    renderApp(<ChartRefCard part={PART} />)
    const link = screen.getByRole("link")
    expect(link).toHaveAttribute("href", tabHref(NET, { section: "results", item: "e1" }))
    expect(link).toHaveTextContent("Capacity")
    expect(link).toHaveTextContent("Open in Results")
  })

  it("links a compare part to the run tab on Compare", () => {
    const part: ChartRefPart = {
      ...PART,
      address: { surface: "run:r1", section: "compare", item: "e1" },
    }
    renderApp(<ChartRefCard part={part} />)
    expect(screen.getByRole("link")).toHaveAttribute(
      "href",
      tabHref({ kind: "run", projectId: "p1", runId: "r1" }, { section: "compare", item: "e1" }),
    )
  })

  it("links an inputs part to the inputs tab on Inputs", () => {
    const part: ChartRefPart = {
      ...PART,
      address: { surface: "inputs:test", section: "inputs", item: "e1" },
    }
    renderApp(<ChartRefCard part={part} />)
    const link = screen.getByRole("link")
    expect(link).toHaveAttribute(
      "href",
      tabHref({ kind: "inputs", projectId: "p1", run: "test" }, { section: "inputs", item: "e1" }),
    )
    expect(link).toHaveTextContent("Open in Inputs")
  })

  it("shows the figure on a plain click, in the tab, section and item its link names", async () => {
    renderApp(<ChartRefCard part={PART} />)
    await userEvent.click(screen.getByRole("link"))
    expect(focusedRef(useLayoutStore.getState())).toEqual(refOf(NET))
    // Results is the default section, so only the item is stored.
    expect(fieldsOf(NET)).toEqual({ item: "e1" })
  })

  it("follows its link when the card is of another project", async () => {
    renderApp(<ChartRefCard part={{ ...PART, project_id: "p2" }} />)
    await userEvent.click(screen.getByRole("link"))
    expect(focusedRef(useLayoutStore.getState())).toBeUndefined()
  })

  it("leaves a modifier click to the browser", async () => {
    renderApp(<ChartRefCard part={PART} />)
    const user = userEvent.setup()
    await user.keyboard("{Control>}")
    await user.click(screen.getByRole("link"))
    expect(focusedRef(useLayoutStore.getState())).toBeUndefined()
  })

  it("marks its tab on hover and clears on leave", async () => {
    renderApp(<ChartRefCard part={PART} />)
    const user = userEvent.setup()
    await user.hover(screen.getByRole("link"))
    expect(useHighlight.getState().key).toBe(`network:${NET.path}`)
    await user.unhover(screen.getByRole("link"))
    expect(useHighlight.getState().key).toBeNull()
  })

  it("marks its tab on keyboard focus and clears on blur", async () => {
    renderApp(<ChartRefCard part={PART} />)
    const user = userEvent.setup()
    await user.tab()
    expect(screen.getByRole("link")).toHaveFocus()
    expect(useHighlight.getState().key).toBe(`network:${NET.path}`)
    await user.tab()
    expect(useHighlight.getState().key).toBeNull()
  })

  it("clears the mark when it unmounts", async () => {
    const { unmount } = renderApp(<ChartRefCard part={PART} />)
    await userEvent.setup().hover(screen.getByRole("link"))
    unmount()
    expect(useHighlight.getState().key).toBeNull()
  })
})
