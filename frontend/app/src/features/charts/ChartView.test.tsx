import { act, screen, waitFor } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"
import { useEffect, useState, type ComponentProps } from "react"
import type { ChartDefinition, ChartRenderResponse } from "@/lib/api/types"
import { chartTheme } from "@/lib/registry/chart-tokens"
import { useThemeStore } from "@/lib/theme"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { compileChart } from "./compilers"
import { chartPalette } from "@/lib/chart-style"
import { fixture, networkDefinition, stringsIn } from "@/test/fixtures/charts/test-fixtures"
import { ChartView } from "./ChartView"

const setOption = vi.fn()
const registerMap = vi.fn()
const dispose = vi.fn()
const init = vi.fn(() => ({
  // EChart's merge call that restores the durations is not a drawn option.
  setOption: (option: unknown, notMerge?: boolean) => {
    if (notMerge) setOption(option)
  },
  dispose,
  getWidth: () => 0,
  getHeight: () => 0,
  resize: vi.fn(),
  on: vi.fn(),
  off: vi.fn(),
  getDom: vi.fn(),
}))
vi.mock("echarts", () => ({ init, registerMap }))
const ensureBasemap = vi.hoisted(() => vi.fn((_id: string) => Promise.resolve()))
vi.mock("@/components/map", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/map")>()),
  ensureBasemap,
}))

afterEach(() => {
  vi.clearAllMocks()
  useThemeStore.setState({ isDark: false })
})

const PROJECT = "44444444-4444-4444-8444-444444444444"
const RENDERED: ChartRenderResponse = fixture("statistics.bar")
const DEFINITION = RENDERED.definition
const NET = networkDefinition("statistics.bar").networks[0]
const GEO: ChartRenderResponse = fixture("capacity_map.capacity_map")
/** Every bus at zero capacity, which the compiler refuses. */
const UNDRAWABLE: ChartRenderResponse = {
  ...GEO,
  data: {
    ...GEO.data,
    kind: "geo",
    pies:
      GEO.data.kind === "geo"
        ? GEO.data.pies.map((pie) => ({
            ...pie,
            slices: pie.slices.map((s) => ({ ...s, value: 0 })),
          }))
        : [],
  },
}
const GEOMETRY: ChartRenderResponse = fixture("geometry.lines")
const FILE_PATH = "inputs/lines.geojson"
const doorBody = (state: string, extra: Record<string, unknown> = {}) => ({
  detail: state,
  state,
  path: FILE_PATH,
  ...extra,
})
/** ECharts' built-in theme name, which no compiled option may carry. */
const BUILTIN_THEME = "dark"

type Applied = {
  series: { type: string }[]
  textStyle: { color: string }
  backgroundColor: string
  geo?: { map: string }
}

function mount(stub: FetchStub, definition = DEFINITION) {
  return renderApp(<ChartView projectId={PROJECT} definition={definition} />, {
    stub,
  })
}

describe("ChartView", () => {
  it("shows the server's detail on a 404, naming the path", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", { detail: `${NET} is no record in this project` }, 404)

    mount(http)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      `${NET} is no record in this project`,
    )
    expect(setOption).not.toHaveBeenCalled()
  })

  it.each([
    [409, "live", `A run is live; ${FILE_PATH} is not settled`],
    [404, "missing", `${FILE_PATH} not found`],
  ])("shows the %i %s state in the frame and asks once", async (status, state, text) => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", doorBody(state), status)

    mount(http, GEOMETRY.definition)

    expect(await screen.findByRole("status")).toHaveTextContent(text)
    expect(screen.queryByRole("alert")).toBeNull()
    expect(screen.queryByRole("progressbar")).toBeNull()
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(1)
    expect(setOption).not.toHaveBeenCalled()
  })

  it("shows the server's refusal detail on a 422", async () => {
    const http = stubFetch()
    http.route(
      "/api/v1/charts/render",
      { detail: "the frame has 3 dimensions; filter carrier to one" },
      422,
    )

    mount(http)

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "the frame has 3 dimensions; filter carrier to one",
    )
  })

  it("posts the definition as the body and draws the compiled option, no theme name", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount(http)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledWith(expect.any(HTMLDivElement))
    expect(init.mock.calls[0]).toHaveLength(1)
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.series[0].type).toBe("bar")
    expect(applied.backgroundColor).toBe("transparent")
    expect(applied.textStyle.color).toBe(chartTheme(false).ink)
    expect(stringsIn(applied)).not.toContain(BUILTIN_THEME)
    expect(http.requests.find((r) => r.path === "/api/v1/charts/render")).toMatchObject({
      method: "POST",
      body: { project_id: PROJECT, definition: DEFINITION },
    })
  })

  it("recompiles for the dark theme without refetching", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", RENDERED)

    mount(http)
    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

    act(() => useThemeStore.setState({ isDark: true }))

    await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.textStyle.color).toBe(chartTheme(true).ink)
    expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(1)
  })

  it("ensures the basemap the compiled geo chart names before the chart draws on it", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEO)

    mount(http, GEO.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const { basemap } = compileChart(GEO, {
      width: 900,
      palette: chartPalette(GEO, false),
    })
    expect(basemap).toBe("europe_countries")
    expect(ensureBasemap).toHaveBeenCalledWith(basemap)
    expect(ensureBasemap.mock.invocationCallOrder[0]).toBeLessThan(init.mock.invocationCallOrder[0])
    const [applied] = setOption.mock.calls.at(-1) as [Applied]
    expect(applied.geo?.map).toBe("europe_countries")
  })

  it("shows the compiler's refusal when the payload cannot be drawn", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", UNDRAWABLE)

    const onChart = vi.fn()
    renderApp(<ChartView projectId={PROJECT} definition={GEO.definition} onChart={onChart} />, {
      stub: http,
    })

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "every bus has zero capacity; nothing to draw",
    )
    expect(onChart).toHaveBeenLastCalledWith(null, UNDRAWABLE, undefined)
    expect(setOption).not.toHaveBeenCalled()
  })

  it("lists the payload's notes under the canvas", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", {
      ...RENDERED,
      notes: ["2 empty series dropped"],
    })

    mount(http)

    expect(await screen.findByText("2 empty series dropped")).toBeInTheDocument()
  })

  it("re-queries while a run holds the file live, then draws after a 200", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      const http = stubFetch()
      http.route("/api/v1/charts/render", doorBody("live"), 409)

      mount(http, GEOMETRY.definition)

      expect(await screen.findByRole("status")).toHaveTextContent(
        `A run is live; ${FILE_PATH} is not settled`,
      )
      expect(setOption).not.toHaveBeenCalled()

      http.route("/api/v1/charts/render", GEOMETRY)
      await vi.advanceTimersByTimeAsync(3100)

      await vi.waitFor(() => expect(setOption).toHaveBeenCalled())
      expect(screen.queryByRole("status")).toBeNull()
      expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it("registers a geometry payload's map before the chart mounts", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEOMETRY)

    mount(http, GEOMETRY.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    const keys = registerMap.mock.calls.map(([key]) => key)
    expect(keys).toContain(GEOMETRY.data.kind === "geometry" ? GEOMETRY.data.key : "")
    expect(Math.max(...registerMap.mock.invocationCallOrder)).toBeLessThan(
      init.mock.invocationCallOrder[0],
    )
  })

  it("keeps a geometry chart mounted when the theme changes", async () => {
    const http = stubFetch()
    http.route("/api/v1/charts/render", GEOMETRY)

    mount(http, GEOMETRY.definition)

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledTimes(1)
    setOption.mockClear()

    act(() => useThemeStore.setState({ isDark: true }))

    await waitFor(() => expect(setOption).toHaveBeenCalled())
    expect(init).toHaveBeenCalledTimes(1)
  })

  describe("a changed definition", () => {
    const OTHER: ChartRenderResponse = fixture("statistics.line")
    const OTHER_PROJECT = "55555555-5555-4555-8555-555555555555"

    /** Answers by definition, holding the next answer for `gate` when one is set. */
    function routeBoth(http: FetchStub, gate?: Promise<void>) {
      http.route("/api/v1/charts/render", async (request) => {
        const body = request.body as { definition: ChartDefinition }
        if (JSON.stringify(body.definition) === JSON.stringify(OTHER.definition)) {
          await gate
          return OTHER
        }
        return RENDERED
      })
    }
    /** Mounts a ChartView and returns the setter that swaps its project and definition in place. */
    function mountPair(http: FetchStub, onChart?: ComponentProps<typeof ChartView>["onChart"]) {
      const handle: { set: (next: { projectId: string; definition: ChartDefinition }) => void } = {
        set: () => {},
      }
      function Host() {
        const [props, setProps] = useState({
          projectId: PROJECT,
          definition: DEFINITION,
        })
        useEffect(() => {
          handle.set = setProps
        }, [setProps])
        return <ChartView {...props} onChart={onChart} />
      }
      renderApp(<Host />, { stub: http })
      return (next: { projectId: string; definition: ChartDefinition }) =>
        act(() => handle.set(next))
    }

    it("keeps the same chart instance and tweens to the new data", async () => {
      expect(OTHER.definition).not.toEqual(DEFINITION)
      const http = stubFetch()
      let release: () => void = () => {}
      routeBoth(http, new Promise((resolve) => (release = resolve)))
      const swap = mountPair(http)
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))
      expect(setOption.mock.calls[0][0]).toMatchObject({ animationDurationUpdate: 0 })

      swap({ projectId: PROJECT, definition: OTHER.definition })
      await waitFor(() =>
        expect(http.requests.filter((r) => r.path === "/api/v1/charts/render")).toHaveLength(2),
      )
      expect(dispose).not.toHaveBeenCalled()
      expect(setOption).toHaveBeenCalledTimes(1)
      release()

      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
      expect(setOption.mock.calls[1][0]).toMatchObject({
        animation: true,
        animationDurationUpdate: 700,
      })
      expect(init).toHaveBeenCalledTimes(1)
      expect(dispose).not.toHaveBeenCalled()
    })

    it("marks the held chart busy and hands onChart nothing until the new render arrives", async () => {
      const http = stubFetch()
      let release: () => void = () => {}
      routeBoth(http, new Promise((resolve) => (release = resolve)))
      const onChart = vi.fn()
      const swap = mountPair(http, onChart)
      await waitFor(() => expect(onChart.mock.calls.at(-1)?.[1]).toEqual(RENDERED))
      expect(document.querySelector("[aria-busy]")).toBeNull()

      swap({ projectId: PROJECT, definition: OTHER.definition })
      await waitFor(() => expect(onChart).toHaveBeenLastCalledWith(null, null, undefined))
      expect(document.querySelector("[aria-busy=true]")).not.toBeNull()
      expect(dispose).not.toHaveBeenCalled()
      release()

      await waitFor(() => expect(onChart.mock.calls.at(-1)?.[1]).toEqual(OTHER))
      expect(onChart.mock.calls.at(-1)?.[0]).not.toBeNull()
      expect(document.querySelector("[aria-busy]")).toBeNull()
    })

    it("never shows another project's chart while the new one loads", async () => {
      const http = stubFetch()
      let release: () => void = () => {}
      routeBoth(http, new Promise((resolve) => (release = resolve)))
      const swap = mountPair(http)
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

      swap({ projectId: OTHER_PROJECT, definition: OTHER.definition })

      await waitFor(() => expect(dispose).toHaveBeenCalledTimes(1))
      expect(setOption).toHaveBeenCalledTimes(1)
      release()
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
      expect(init).toHaveBeenCalledTimes(2)
    })

    it("keeps the previous render off the screen while a changed definition polls a live file", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      try {
        const http = stubFetch()
        routeBoth(http)
        const swap = mountPair(http)
        await vi.waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

        let release: () => void = () => {}
        const gate = new Promise<void>((resolve) => (release = resolve))
        let asked = 0
        http.route(
          "/api/v1/charts/render",
          async () => {
            if (++asked > 1) await gate
            return doorBody("live")
          },
          409,
        )
        swap({ projectId: PROJECT, definition: OTHER.definition })
        expect(await screen.findByRole("status")).toBeInTheDocument()

        await vi.advanceTimersByTimeAsync(3100)

        // The poll is pending: the loading pulse shows, not the previous definition's chart.
        expect(document.querySelector(".animate-pulse")).not.toBeNull()
        release()
      } finally {
        vi.useRealTimers()
      }
    })

    it("shows the loading pulse, not the previous definition's compile error", async () => {
      const http = stubFetch()
      let release: () => void = () => {}
      const gate = new Promise<void>((resolve) => (release = resolve))
      http.route("/api/v1/charts/render", async (request) => {
        const body = JSON.stringify((request.body as { definition: ChartDefinition }).definition)
        if (body === JSON.stringify(DEFINITION)) return RENDERED
        if (body === JSON.stringify(GEO.definition)) return UNDRAWABLE
        await gate
        return OTHER
      })
      const swap = mountPair(http)
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))
      swap({ projectId: PROJECT, definition: GEO.definition })
      expect(await screen.findByRole("alert")).toHaveTextContent("nothing to draw")

      swap({ projectId: PROJECT, definition: OTHER.definition })

      await waitFor(() => expect(screen.queryByRole("alert")).toBeNull())
      expect(document.querySelector(".animate-pulse")).not.toBeNull()
      // The chart drawn before the refused one does not come back either.
      expect(document.querySelector("[aria-busy]")).toBeNull()
      release()
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(2))
      expect(document.querySelector(".animate-pulse")).toBeNull()
    })

    it("hands onChart no payload while an error replaces a drawn chart", async () => {
      const http = stubFetch()
      routeBoth(http)
      const onChart = vi.fn()
      const swap = mountPair(http, onChart)
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))
      expect(onChart.mock.calls.at(-1)?.[1]).toEqual(RENDERED)

      http.reply({ detail: "refused" }, 422)
      swap({ projectId: PROJECT, definition: OTHER.definition })

      expect(await screen.findByRole("alert")).toHaveTextContent("refused")
      await waitFor(() => expect(onChart.mock.calls.at(-1)?.[1]).toBeNull())
    })

    it("keeps a chart with its own data and notes when a refetch answers a file state", async () => {
      const http = stubFetch()
      http.route("/api/v1/charts/render", RENDERED)
      const { client } = renderApp(<ChartView projectId={PROJECT} definition={DEFINITION} />, {
        stub: http,
      })
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

      http.reply(doorBody("live"), 409)
      await act(() => client.invalidateQueries({ queryKey: ["chart-render"] }))

      expect(await screen.findByRole("status")).toBeInTheDocument()
      expect(dispose).not.toHaveBeenCalled()
    })

    it("takes the old chart down while its rewritten network converts", async () => {
      const http = stubFetch()
      http.route(`/api/v1/projects/${PROJECT}/networks`, { data: [] })
      http.route("/api/v1/charts/render", RENDERED)
      const onChart = vi.fn()
      const { client } = renderApp(
        <ChartView projectId={PROJECT} definition={DEFINITION} onChart={onChart} />,
        { stub: http },
      )
      await waitFor(() => expect(setOption).toHaveBeenCalledTimes(1))

      http.route("/api/v1/charts/render", doorBody("converting"), 409)
      await act(() => client.invalidateQueries({ queryKey: ["chart-render"] }))

      expect(await screen.findByRole("status")).toHaveTextContent("is being converted")
      expect(dispose).toHaveBeenCalled()
      expect(onChart.mock.calls.at(-1)?.[1]).toBeNull()
    })
  })
})
