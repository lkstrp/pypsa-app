/** The stage's search pick and frame focus, over a recording stand-in for the engine. */
import { createPortal } from "react-dom"
import { fireEvent, render, screen } from "@testing-library/react"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { MapCanvasProps } from "@/components/map"
import { MapStage } from "./MapStage"
import type { LayerMap } from "./use-layer-map"

const engine = vi.hoisted(() => ({
  flyTo: vi.fn(),
  palette: null as { search: { onPick(id: string): void } | null } | null,
}))

vi.mock("@/components/map", async (importOriginal) => {
  const original = await importOriginal<typeof import("@/components/map")>()
  return {
    ...original,
    MapCanvas: (props: MapCanvasProps) => {
      const { handleRef } = props
      if (handleRef && typeof handleRef === "object") {
        ;(handleRef as { current: unknown }).current = { fit: vi.fn(), flyTo: engine.flyTo }
      }
      return <div data-testid="map-canvas">{props.children}</div>
    },
  }
})

vi.mock("./LayersPalette", () => ({
  LayersPalette: (props: { search: { onPick(id: string): void } | null }) => {
    engine.palette = props
    return <button>palette</button>
  },
}))

const onPick = vi.fn()
const map = {
  groups: [],
  bounds: null,
  merged: null,
  canvas: { mode: "pan", onPick: vi.fn(), onLasso: vi.fn() },
  hoverBlocks: () => [],
  activeView: { data: "DATA" },
  activeType: {
    search: () => [],
    locate: (data: unknown, id: string) => (data === "DATA" && id === "bus:A" ? [3, 4] : null),
  },
  selection: {
    mode: "pan",
    setMode: vi.fn(),
    onSurfaceKeyDown: vi.fn(),
    search: { query: "", hits: [], onQuery: vi.fn(), onPick },
  },
} as unknown as LayerMap

function stage(zoom: number) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MapStage
        map={map}
        rows={[{} as never]}
        viewport={{ center: [0, 0], zoom } as never}
        onViewport={vi.fn()}
        panel
        onPanel={vi.fn()}
        renderPanel={() => (
          <>
            <input aria-label="slider" />
            {createPortal(<span>portaled</span>, document.body)}
          </>
        )}
      />
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  engine.flyTo.mockClear()
  onPick.mockClear()
})

describe("search pick", () => {
  it("selects, then flies to the bus at no less than the minimum zoom", () => {
    stage(2)
    engine.palette!.search!.onPick("bus:A")
    expect(onPick).toHaveBeenCalledWith("bus:A")
    expect(engine.flyTo).toHaveBeenCalledWith([3, 4], 7)
  })

  it("keeps a higher current zoom", () => {
    stage(10)
    engine.palette!.search!.onPick("bus:A")
    expect(engine.flyTo).toHaveBeenCalledWith([3, 4], 10)
  })

  it("selects without flying when the id has no position", () => {
    stage(2)
    engine.palette!.search!.onPick("bus:Z")
    expect(onPick).toHaveBeenCalledWith("bus:Z")
    expect(engine.flyTo).not.toHaveBeenCalled()
  })
})

describe("frame pointerdown focus", () => {
  it("focuses the frame for the map surface", () => {
    const { container } = stage(2)
    const frame = container.querySelector<HTMLElement>("[tabindex='-1']")!
    fireEvent.pointerDown(screen.getByTestId("map-canvas"))
    expect(document.activeElement).toBe(frame)
  })

  it("leaves focus alone for events from the panel or palette", () => {
    const { container } = stage(2)
    const frame = container.querySelector<HTMLElement>("[tabindex='-1']")!
    fireEvent.pointerDown(screen.getByLabelText("slider"))
    fireEvent.pointerDown(screen.getByText("palette"))
    expect(document.activeElement).not.toBe(frame)
  })

  it("leaves focus alone for a press outside the frame's DOM, such as a portaled popover", () => {
    const { container } = stage(2)
    const frame = container.querySelector<HTMLElement>("[tabindex='-1']")!
    fireEvent.pointerDown(screen.getByText("portaled"))
    expect(document.activeElement).not.toBe(frame)
  })

  it("leaves focus alone when the event is default-prevented", () => {
    const { container } = stage(2)
    const frame = container.querySelector<HTMLElement>("[tabindex='-1']")!
    const canvas = screen.getByTestId("map-canvas")
    canvas.addEventListener("pointerdown", (e) => e.preventDefault())
    fireEvent.pointerDown(canvas)
    expect(document.activeElement).not.toBe(frame)
  })
})
