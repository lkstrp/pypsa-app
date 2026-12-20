import { act, cleanup, render, screen } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import "@/workspace/kinds"
import { TabProvider, type TabDescriptor } from "@/workspace"
import { LayersDrawer } from "./LayersDrawer"
import { useMapUiStore } from "./ui"

vi.mock("./LayersView", () => ({
  default: ({ desc }: { desc: { mapId: string } }) => <button>layers {desc.mapId}</button>,
}))

const map = (mapId: string): TabDescriptor => ({ kind: "map", projectId: "p1", mapId })

const half = (mapId: string) => (
  <section data-compare-half="map">
    <TabProvider groupId="g1" desc={map(mapId)}>
      <LayersDrawer />
    </TabProvider>
  </section>
)

const drawer = (mapId: string) => useMapUiStore.getState().byMap[mapId]?.drawer

beforeEach(() => {
  const open = { sheet: false, drawer: true, legend: true, picker: null }
  useMapUiStore.setState({ byMap: { left: open, right: open }, views: {}, tabHosts: {} })
})
afterEach(cleanup)

describe("LayersDrawer in a compare of two maps", () => {
  it("an Escape closes only the drawer of the half it came from", () => {
    render(
      <div data-group-id="g1">
        {half("left")}
        {half("right")}
      </div>,
    )
    const target = screen.getByText("layers right")
    target.focus()
    act(() => {
      target.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))
    })

    expect(drawer("right")).toBe(false)
    expect(drawer("left")).toBe(true)
  })
})
