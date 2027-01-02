/**
 * The Tables section for a network tab, one component's rows on `ui/table` with a
 * sticky name column and keyboard-activatable rows sharing the selection the map
 * section reads. Pins down that headers and cells agree on the visible columns, and
 * that click, Enter, and Space all write the same selection.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { TabProvider } from "@/workspace"
import type { TabDescriptor, TabEntry } from "@/workspace"
import { resetLayoutStore, seedTabs, tabStateOf } from "@/workspace/layout/test-support"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import type { components } from "@/lib/api/schema"
import TablesView from "./TablesView"

const NETWORK_ID = "n1"

type Table = components["schemas"]["ComponentDataResponse"]

const attribute = (group: "input" | "result" | "own") => ({ group })

const generatorTable: Table = {
  component: "Generator",
  limit: 50,
  offset: 0,
  attributes: { bus: attribute("input"), carrier: attribute("input"), p_nom: attribute("input") },
  columns: ["bus", "carrier", "p_nom"],
  index: ["gen1", "gen2"],
  data: [
    ["bus1", "gas", 100],
    ["bus2", "wind", 50],
  ],
  dtypes: { bus: "object", carrier: "object", p_nom: "float64" },
  series: {},
  total: 2,
}

const network: components["schemas"]["NetworkDetail"] = {
  path: NETWORK_ID,
  name: "Grid",
  state: "ready",
  origin: "workflow",
  effective_role: "editor",
  components_count: { Generator: 2 },
}

const emptyTable = {
  component: "Carrier",
  limit: 50,
  offset: 0,
  attributes: {},
  columns: [],
  index: [],
  data: [],
  dtypes: {},
  series: {},
  total: 0,
}

let http: FetchStub

const DESC: TabDescriptor = { kind: "network", path: NETWORK_ID, projectId: "p1" }
const entryOf = () => ({ state: tabStateOf(DESC) })

function Harness() {
  return (
    <TabProvider groupId="g1" desc={DESC}>
      <TablesView projectId="p1" path={NETWORK_ID} />
    </TabProvider>
  )
}

const setup = (
  fields: TabEntry["state"]["fields"] = {},
  scratch: TabEntry["state"]["scratch"] = {},
) => {
  seedTabs([DESC], { fields, scratch: scratch })

  renderApp(<Harness />, { stub: http })
}

/** The <tr> for a row, which is what carries the keyboard affordance. */
const rowFor = (name: string) => screen.getByText(name).closest("tr") as HTMLElement

beforeEach(() => {
  http = stubFetch()
  resetLayoutStore()
  http.route(`/api/v1/projects/p1/networks`, { data: [] })
  http.route(`/api/v1/projects/p1/networks/detail`, network)
  http.route(`/api/v1/projects/p1/networks/components/Carrier`, emptyTable)
  http.route(`/api/v1/projects/p1/networks/components/Generator`, generatorTable)
})

describe("TablesView", () => {
  it("lists each component under its served class name and count, in served order", async () => {
    http.route(`/api/v1/projects/p1/networks/detail`, {
      ...network,
      components_count: { StorageUnit: 3, Generator: 2 },
    })
    http.route(`/api/v1/projects/p1/networks/components/StorageUnit`, {
      ...emptyTable,
      component: "StorageUnit",
    })
    setup()

    const trigger = await screen.findByRole("combobox")
    await waitFor(() => expect(trigger).toHaveTextContent("StorageUnit (3)"))

    await userEvent.click(trigger)
    const options = await screen.findAllByRole("option")
    expect(options.map((o) => o.textContent)).toEqual(["StorageUnit (3)", "Generator (2)"])
  })

  it("renders a header per visible column and a row per index", async () => {
    setup()
    expect(await screen.findByText("gen1")).toBeInTheDocument()

    expect(screen.getByRole("columnheader", { name: "name" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "bus" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "carrier" })).toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "p_nom" })).toBeInTheDocument()

    expect(screen.getByText("gen2")).toBeInTheDocument()
    expect(screen.getByText("bus1")).toBeInTheDocument()
    expect(screen.getByText("bus2")).toBeInTheDocument()
  })

  it("Enter on a focused row writes component and row into the tab state", async () => {
    setup()
    await screen.findByText("gen1")

    const row = rowFor("gen1")
    row.focus()
    expect(row).toHaveFocus()
    await userEvent.keyboard("{Enter}")

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen1")
    })
  })

  it("Space on a focused row selects it", async () => {
    setup()
    await screen.findByText("gen1")

    rowFor("gen1").focus()
    await userEvent.keyboard(" ")

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen1")
    })
  })

  it("click selects the row", async () => {
    setup()
    await screen.findByText("gen1")

    await userEvent.click(screen.getByText("gen2"))

    await waitFor(() => {
      expect(entryOf()?.state.fields.component).toBe("Generator")
      expect(entryOf()?.state.fields.row).toBe("gen2")
    })
  })

  it("seeds the search from the row field and keeps the scratch sort and hidden columns", async () => {
    setup(
      { component: "Generator", row: "bus7" },
      { tables: { Generator: { sortBy: "p_nom", hiddenCols: ["carrier"] } } },
    )
    await screen.findByText("gen1")

    expect(screen.getByPlaceholderText("Search…")).toHaveValue("bus7")
    expect(screen.queryByRole("columnheader", { name: "carrier" })).not.toBeInTheDocument()
    expect(screen.queryByText("gas")).not.toBeInTheDocument()
    expect(screen.getByRole("columnheader", { name: "bus" })).toBeInTheDocument()
    await waitFor(() => {
      const queries = http.requests
        .filter((r) => r.path.endsWith("/components/Generator"))
        .map((r) => r.url)
      expect(queries.at(-1)).toContain("search=bus7")
      expect(queries.at(-1)).toContain("sort_by=p_nom")
    })
    expect(entryOf()?.state.scratch).toEqual({
      tables: { Generator: { sortBy: "p_nom", hiddenCols: ["carrier"] } },
    })
  })

  it("keeps a typed search out of scratch and across a row click", async () => {
    setup({ component: "Generator" })
    await screen.findByText("gen1")

    await userEvent.type(screen.getByPlaceholderText("Search…"), "gen")
    await userEvent.click(screen.getByText("gen2"))

    await waitFor(() => expect(entryOf()?.state.fields.row).toBe("gen2"))
    expect(screen.getByPlaceholderText("Search…")).toHaveValue("gen")
    expect(entryOf()?.state.scratch).toEqual({})
  })

  describe("attribute metadata", () => {
    const withMeta = () =>
      http.route(`/api/v1/projects/p1/networks/components/Generator`, {
        ...generatorTable,
        description: "Power generator.",
        attributes: {
          p_nom: { group: "input", unit: "MW", description: "Nominal power", default: 0 },
          bus: { group: "input", unit: null, description: null, default: "" },
        },
      })

    it("captions the component and shows a column's unit, and its details in the header tooltip", async () => {
      withMeta()
      setup()
      expect(await screen.findByText("Power generator.")).toBeInTheDocument()
      expect(screen.getByText("MW")).toBeInTheDocument()
      await userEvent.hover(screen.getByRole("button", { name: /p_nom/ }))
      expect(await screen.findByText("Nominal power")).toBeInTheDocument()
      expect(screen.getByText(/· float64/)).toBeInTheDocument()
      expect(screen.getByText("Default: 0")).toBeInTheDocument()
    })

    it("keeps the single-line tooltip for a column without metadata", async () => {
      withMeta()
      setup()
      await userEvent.hover(await screen.findByRole("button", { name: /^bus/ }))
      expect(await screen.findByText(/· object/)).toBeInTheDocument()
      expect(screen.queryByText(/Default:/)).not.toBeInTheDocument()
    })

    it("shows no caption without a description", async () => {
      setup()
      await screen.findByText("gen1")
      expect(screen.queryByText("Power generator.")).not.toBeInTheDocument()
    })
  })
})

/** The Attributes menu in reading order, each heading followed by its columns. */
async function openAttributesMenu() {
  await userEvent.click(screen.getByRole("button", { name: "Attributes" }))
  const menu = await screen.findByRole("menu")
  const entries = menu.querySelectorAll(
    '[data-slot="dropdown-menu-label"], [role="menuitemcheckbox"]',
  )
  return [...entries].map((e) => e.textContent)
}

describe("TablesView column groups", () => {
  const flywheel: Table = {
    component: "Flywheel",
    limit: 100,
    offset: 0,
    // Interleaved, as no PyPSA list in the client could predict.
    columns: ["notes", "bus", "p", "inertia", "owner"],
    attributes: {
      notes: attribute("own"),
      bus: attribute("input"),
      p: attribute("result"),
      inertia: attribute("input"),
      owner: attribute("own"),
    },
    index: ["fw1"],
    data: [["a", "bus1", 1, 2, "b"]],
    dtypes: { notes: "object", bus: "object", p: "float64", inertia: "float64", owner: "object" },
    series: {},
    total: 1,
  }

  beforeEach(() => {
    http.route(`/api/v1/projects/p1/networks/detail`, {
      ...network,
      components_count: { Flywheel: 1 },
    })
    http.route(`/api/v1/projects/p1/networks/components/Flywheel`, flywheel)
  })

  it("heads the menu with the groups the API names, once each, for an unknown type", async () => {
    setup()
    await screen.findByText("fw1")

    expect(await openAttributesMenu()).toEqual([
      "Inputs",
      "bus",
      "inertia",
      "Results",
      "p",
      "Own columns",
      "notes",
      "owner",
    ])
  })

  it("keeps the API's column order in the table", async () => {
    setup()
    await screen.findByText("fw1")

    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual([
      "name",
      ...flywheel.columns,
    ])
  })

  it("names the group in a column's hint", async () => {
    setup()
    await userEvent.hover(await screen.findByRole("button", { name: /^notes/ }))

    expect(await screen.findByText("Own columns · object")).toBeInTheDocument()
  })
})

describe("TablesView series cells", () => {
  it("writes 'series' where the API marks one and keeps the dash in an empty cell", async () => {
    http.route(`/api/v1/projects/p1/networks/components/Generator`, {
      ...generatorTable,
      data: [
        ["bus1", "gas", null],
        ["bus2", null, null],
      ],
      series: { p_nom: [1] },
    })
    setup()
    await screen.findByText("gen1")

    const cells = (name: string) =>
      [...rowFor(name).querySelectorAll("td")].map((td) => td.textContent)
    expect(cells("gen1")).toEqual(["gen1", "bus1", "gas", "–"])
    expect(cells("gen2")).toEqual(["gen2", "bus2", "–", "series"])
    expect(screen.getByText("series")).toHaveClass("text-muted-foreground")
  })
})

describe("TablesView repeated names", () => {
  it("names the scenario of each row beside its name", async () => {
    http.route(`/api/v1/projects/p1/networks/components/Generator`, {
      ...generatorTable,
      index: ["wind1", "wind1"],
      scenarios: ["low", "high"],
    })
    setup()

    expect((await screen.findByText("low")).closest("td")).toHaveTextContent("wind1low")
    expect(screen.getByText("high").closest("td")).toHaveTextContent("wind1high")
  })

  it("renders every row of the page, also after the rows change", async () => {
    const path = `/api/v1/projects/p1/networks/components/Generator`
    const page = (index: string[], buses: string[]): Table => ({
      ...generatorTable,
      columns: ["bus"],
      index,
      data: buses.map((b) => [b]),
      total: index.length,
    })
    http.route(path, page(["gen1", "gen1", "gen2"], ["low", "high", "other"]))
    setup()
    await screen.findByText("low")
    const body = () => [...document.querySelectorAll("tbody tr")].map((r) => r.textContent)
    expect(body()).toEqual(["gen1low", "gen1high", "gen2other"])

    http.route(path, page(["gen2", "gen1", "gen1"], ["other", "low", "high"]))
    await userEvent.click(screen.getByRole("button", { name: "bus" }))

    await waitFor(() => expect(body()).toEqual(["gen2other", "gen1low", "gen1high"]))
  })
})

describe("TablesView carrier swatches", () => {
  it("colours a carrier cell from the network's Carrier table", async () => {
    http.route(`/api/v1/projects/p1/networks/components/Carrier`, {
      ...emptyTable,
      attributes: { color: attribute("input") },
      columns: ["color"],
      index: ["gas"],
      data: [["#123456"]],
      dtypes: { color: "object" },
      total: 1,
    })
    setup()

    const cell = (await screen.findByText("gas")).closest("td") as HTMLElement
    await waitFor(() =>
      expect(cell.querySelector<HTMLElement>('[data-slot="swatch"]')?.style.cssText).toContain(
        "#123456",
      ),
    )
  })
})

describe("TablesView numeric alignment", () => {
  it("right-aligns a float column and leaves string and pinned columns alone", async () => {
    setup()
    await screen.findByText("gen1")

    expect(screen.getByRole("columnheader", { name: "p_nom" })).toHaveClass("text-right")
    expect(screen.getByText("100").closest("td")).toHaveClass("text-right")
    expect(screen.getByRole("columnheader", { name: "bus" })).not.toHaveClass("text-right")
    expect(screen.getByText("bus1").closest("td")).not.toHaveClass("text-right")
    expect(screen.getByRole("columnheader", { name: "name" })).not.toHaveClass("text-right")
    expect(screen.getByText("gen1").closest("td")).not.toHaveClass("text-right")
  })
})
