/**
 * MapPalette wires third-party menu and popover primitives together, which is
 * exactly where a wrong nesting throws only once the user opens it (Base UI's
 * GroupLabel-without-Group error). Pinned here so that class of bug shows up
 * in CI instead of in the browser.
 */
import { renderHook, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useBasemap } from "@/components/map"
import { useBasemapStore } from "@/components/map/basemap"
import { renderApp } from "@/test/query-harness"
import { branchKeys } from "@/features/map"
import { MapPalette } from "./palette"
import type { MapGeoResponse } from "@/lib/api/types"

const GEO: MapGeoResponse = {
  version: "v1",
  carrier: "AC",
  carriers: [],
  conversions: {},
  dropped: 0,
  units: {},
  locations: { name: [], bus: [], x: [], y: [], country: [], v_nom: [] },
  edges: {
    name: ["L_AB", "K_CD"],
    component: ["Line", "Link"],
    carrier: [null, "H2"],
    loc0: ["A", "C"],
    loc1: ["B", "D"],
    x0: [0, 0],
    y0: [0, 0],
    x1: [1, 1],
    y1: [1, 1],
    length: [1, 1],
    geometry: [null, null],
  },
}

const renderPalette = (overrides: Partial<Parameters<typeof MapPalette>[0]> = {}) => {
  return renderApp(
    <MapPalette
      mode="pan"
      onMode={vi.fn()}
      onFit={vi.fn()}
      search={{ query: "", onQuery: vi.fn(), hits: [], onPick: vi.fn() }}
      layers={{
        keys: branchKeys(GEO),
        hidden: new Set(),
        onToggle: vi.fn(),
        hasGeometry: false,
        geometry: false,
        onGeometry: vi.fn(),
      }}
      {...overrides}
    />,
  )
}

// The first test picks through the real, persisted store; without this the pick would leak into the later radios.
beforeEach(() => {
  localStorage.clear()
  useBasemapStore.setState({ basemap: null })
})

describe("MapPalette layers menu", () => {
  it("lists the basemap radios and the branch layers, and picks into the basemap store", async () => {
    const user = userEvent.setup()
    renderPalette()

    await user.click(screen.getByRole("button", { name: "Layers" }))

    expect(await screen.findByText("Basemap")).toBeInTheDocument()
    expect(screen.getByRole("menuitemcheckbox", { name: "Line" })).toBeInTheDocument()
    expect(screen.getByRole("menuitemcheckbox", { name: "Link · H2" })).toBeInTheDocument()
    // The network has no real line paths to offer.
    expect(
      screen.queryByRole("menuitemcheckbox", { name: "Real line paths" }),
    ).not.toBeInTheDocument()
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(3)
    expect(screen.getByRole("menuitemradio", { name: "Light" })).toHaveAttribute(
      "aria-checked",
      "true",
    )
    await user.click(screen.getByRole("menuitemradio", { name: "Dark" }))
    expect(renderHook(() => useBasemap()).result.current).toMatchObject({
      basemap: "dark",
      explicit: true,
    })
  })

  it("shows the real line paths item checked per geometry and flips it", async () => {
    const user = userEvent.setup()
    const onGeometry = vi.fn()
    renderPalette({
      layers: {
        keys: branchKeys(GEO),
        hidden: new Set(),
        onToggle: vi.fn(),
        hasGeometry: true,
        geometry: true,
        onGeometry,
      },
    })

    await user.click(screen.getByRole("button", { name: "Layers" }))

    const paths = await screen.findByRole("menuitemcheckbox", { name: "Real line paths" })
    expect(paths).toHaveAttribute("aria-checked", "true")
    await user.click(paths)
    expect(onGeometry).toHaveBeenCalledWith(false)
  })
})

describe("MapPalette search popover", () => {
  it("labels its input and caps the shown hits at 8 even when more are passed", async () => {
    const user = userEvent.setup()
    const hits = Array.from({ length: 12 }, (_, i) => `bus-${i}`)
    renderPalette({ search: { query: "bus", onQuery: vi.fn(), hits, onPick: vi.fn() } })

    await user.click(screen.getByRole("button", { name: "Search buses" }))

    expect(await screen.findByRole("textbox", { name: "Search buses" })).toBeInTheDocument()
    expect(screen.getByText("bus-0")).toBeInTheDocument()
    expect(screen.getByText("bus-7")).toBeInTheDocument()
    expect(screen.queryByText("bus-8")).not.toBeInTheDocument()
    expect(screen.queryByText("bus-11")).not.toBeInTheDocument()
  })
})
