import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import type { MapSpec } from "@/lib/api/types"
import type { LayerState } from "./layers/contract"
import { LAYER_TYPES } from "./layers/registry"
import { LayerSheet } from "./LayerSheet"
import type { LayerRowModel } from "./model"
import { useMapUiStore } from "./ui"

const doc = vi.hoisted(() => ({ editable: true, update: vi.fn() }))
vi.mock("./doc", () => ({ useMapDoc: () => doc }))

const gridParams = LAYER_TYPES.defaults("grid") as Record<string, unknown>

const row = (extra: Partial<LayerRowModel> = {}): LayerRowModel => ({
  id: "l1",
  name: "Wind",
  type: "grid",
  hidden: false,
  status: "ok",
  stateText: null,
  stateError: false,
  opacity: 0.8,
  legend: { name: "Wind speed", unit: "m/s", scale: null, hint: null },
  instance: {
    id: "l1",
    type: "grid",
    source: { kind: "file", path: "data/wind.tif", hash: "old" },
    params: gridParams,
    visible: true,
  },
  ...extra,
})

const ready: LayerState<unknown> = {
  kind: "ready",
  hash: "new",
  data: {
    data: {
      kind: "grid",
      values: [[1, 9]],
      x: [0, 1],
      y: [0],
      bbox: [0, 0, 1, 1],
    },
  },
}

const spec = (): MapSpec =>
  ({
    version: 1,
    layers: [
      {
        id: "l1",
        type: "grid",
        source: { kind: "file", path: "data/wind.tif", hash: "old" },
        params: gridParams,
        visible: true,
      },
    ],
  }) as unknown as MapSpec

/** The spec `update` was last called with, after applying its edit. */
const edited = (): MapSpec => doc.update.mock.lastCall![0](spec())

const setup = (r = row(), state: LayerState<unknown> = ready) =>
  render(<LayerSheet projectId="p1" mapId="m1" row={r} state={state} onClose={vi.fn()} />)

beforeEach(() => {
  doc.editable = true
  doc.update.mockReset()
  useMapUiStore.setState(useMapUiStore.getInitialState())
})
afterEach(() => vi.restoreAllMocks())

describe("LayerSheet", () => {
  it("shows the legend and the type's controls on Style", () => {
    setup()
    expect(screen.getByText("Wind speed")).toBeInTheDocument()
    expect(screen.getByLabelText("Band")).toBeInTheDocument()
  })

  it("shows the default band as a placeholder", () => {
    setup()
    expect(screen.getByLabelText("Band")).toHaveAttribute("placeholder", "1")
  })

  it("turns a controls edit into a spec edit", async () => {
    setup()
    await userEvent.type(screen.getByLabelText("Band"), "2")
    expect(edited().layers![0]!.params).toMatchObject({ query: { band: 2 } })
  })

  it("turns an opacity change into a spec edit", async () => {
    setup()
    screen.getByRole("slider").focus()
    await userEvent.keyboard("{ArrowRight}")
    expect(edited().layers![0]!.opacity).toBeCloseTo(0.85)
  })

  it("shows the opacity as a percentage", () => {
    setup()
    expect(screen.getByText("80%")).toBeInTheDocument()
  })

  it("lists only the types that accept the source", async () => {
    setup()
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("data/wind.tif")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("combobox", { name: "Layer type" }))
    expect(await screen.findAllByRole("option")).toHaveLength(1)
    expect(screen.getByRole("option", { name: "Grid raster" })).toBeInTheDocument()
  })

  it("resets params to the new type's defaults on a type change", async () => {
    vi.spyOn(LAYER_TYPES, "typesFor").mockReturnValue(["grid", "geometry"])
    setup(
      row({
        instance: {
          ...row().instance,
          params: { ...gridParams, query: { band: 4 } },
        },
      }),
    )
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    await userEvent.click(screen.getByRole("combobox", { name: "Layer type" }))
    await userEvent.click(await screen.findByRole("option", { name: "Geometry" }))
    expect(edited().layers![0]).toMatchObject({
      type: "geometry",
      params: LAYER_TYPES.defaults("geometry"),
    })
  })

  it("offers Mark as seen for a changed source", async () => {
    setup(row({ status: "changed" }))
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("Source changed since this map was saved")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Mark as seen" }))
    expect(edited().layers![0]!.source.hash).toBe("new")
  })

  it("offers Repair for a missing source and opens the picker on it", async () => {
    setup(row({ status: "missing" }), {
      kind: "missing",
      path: "data/wind.tif",
    })
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("Source missing")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Repair…" }))
    expect(useMapUiStore.getState().byMap.m1?.picker).toEqual({
      mode: "repair",
      layerId: "l1",
    })
  })

  it("keeps the controls after the params fail to render", () => {
    const params = { ...gridParams, query: { band: 2 } }
    setup(row({ instance: { ...row().instance, params } }), {
      kind: "state",
      text: "band 2 is out of range; the file has 1 band",
    })
    expect(screen.getByLabelText("Band")).toHaveValue(2)
  })

  it("keeps the last loaded payload while the next render is pending", () => {
    const view = setup()
    view.rerender(
      <LayerSheet
        projectId="p1"
        mapId="m1"
        row={row()}
        state={{ kind: "pending" }}
        onClose={vi.fn()}
      />,
    )
    expect(screen.getByLabelText("Range min")).toHaveAttribute("placeholder", "1")
  })

  it("is read-only for a viewer", async () => {
    doc.editable = false
    setup(row({ status: "changed" }))
    expect(screen.getByLabelText("Band")).toBeDisabled()
    expect(screen.getByRole("slider")).toBeDisabled()
    expect(screen.getByText("Wind speed")).toBeInTheDocument()
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("data/wind.tif")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Mark as seen" })).not.toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Layer type" })).toBeDisabled()
  })

  it("shows the render error in the Source section", async () => {
    setup(row({ stateText: "Unknown column 'p_nom'" }))
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("Unknown column 'p_nom'")).toBeInTheDocument()
  })

  it("keeps the Band input focused while the edited band loads", async () => {
    const view = setup()
    await userEvent.type(screen.getByLabelText("Band"), "1")
    expect(doc.update).toHaveBeenCalled()
    // A new band is a new render query key, so the layer goes pending.
    view.rerender(
      <LayerSheet
        projectId="p1"
        mapId="m1"
        row={row()}
        state={{ kind: "pending" }}
        onClose={vi.fn()}
      />,
    )
    expect(screen.getByLabelText("Band")).toHaveFocus()
  })

  it("colours a failure destructive and a file still arriving muted", async () => {
    const view = setup(row({ stateText: "Unknown column 'p_nom'", stateError: true }))
    await userEvent.click(screen.getByRole("tab", { name: "Data" }))
    expect(screen.getByText("Unknown column 'p_nom'")).toHaveClass("text-destructive")
    view.rerender(
      <LayerSheet
        projectId="p1"
        mapId="m1"
        row={row({ stateText: "Fetching x to the hub", stateError: false })}
        state={ready}
        onClose={vi.fn()}
      />,
    )
    expect(screen.getByText("Fetching x to the hub")).not.toHaveClass("text-destructive")
  })
})
