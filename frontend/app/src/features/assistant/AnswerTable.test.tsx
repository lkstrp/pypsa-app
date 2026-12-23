/** Answer tables: right-aligned number columns, Copy table and Add to report. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, describe, expect, it } from "vitest"
import {
  EMPTY_CONTENTS,
  PROJECT,
  renderApp,
  routeProject,
  stubClipboard,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { ChatProjectContext } from "./chat-project"
import { Response } from "./Response"

const REPORT_ID = "00000000-0000-4000-8000-000000000001"
const restores: (() => void)[] = []
afterEach(() => restores.splice(0).forEach((restore) => restore()))

function mount(markdown: string, role: "editor" | "viewer" = "editor", withProject = true) {
  const http = stubFetch()
  routeProject(
    http,
    { ...PROJECT, effective_role: role },
    {
      contents: {
        ...EMPTY_CONTENTS,
        reports: [
          {
            id: REPORT_ID,
            name: "Alpha",
            slug: "alpha",
            network_paths: [],
            created_at: "2026-08-01T10:00:00Z",
            updated_at: "2026-08-01T10:00:00Z",
          },
        ],
      },
    },
  )
  renderApp(
    <ChatProjectContext.Provider value={withProject ? PROJECT.id : null}>
      <Response>{markdown}</Response>
    </ChatProjectContext.Provider>,
    { stub: http },
  )
  return http
}

const appends = (http: FetchStub) => http.requests.filter((r) => r.path.endsWith("/append"))

const TABLE = "| Carrier | GW |\n| --- | --- |\n| solar | 12 |\n| wind | **112** |\n"

describe("answer table alignment", () => {
  it("right-aligns a number column with its header, not the text column", async () => {
    mount(TABLE)
    const gw = await screen.findByRole("columnheader", { name: "GW" })
    expect(gw.style.textAlign).toBe("right")
    expect(screen.getByRole("cell", { name: "12" }).style.textAlign).toBe("right")
    expect(screen.getByRole("cell", { name: "112" }).style.textAlign).toBe("right")
    expect(screen.getByRole("columnheader", { name: "Carrier" }).style.textAlign).not.toBe("right")
    expect(screen.getByRole("cell", { name: "solar" }).style.textAlign).not.toBe("right")
  })

  it("leaves a column with a text cell alone", async () => {
    mount("| A | B |\n| --- | --- |\n| 1 | 2 |\n| 3 | tbd |\n")
    expect((await screen.findByRole("columnheader", { name: "B" })).style.textAlign).not.toBe(
      "right",
    )
    expect(screen.getByRole("columnheader", { name: "A" }).style.textAlign).toBe("right")
  })

  it("does not count a reference chip as a number", async () => {
    mount('| A |\n| --- |\n| 1 |\n| :network{id="base.nc"} |\n')
    expect((await screen.findByRole("columnheader", { name: "A" })).style.textAlign).not.toBe(
      "right",
    )
  })
})

describe("Copy table", () => {
  it("puts the table on the clipboard as tab-separated text", async () => {
    mount(TABLE)
    const user = userEvent.setup()
    const clip = stubClipboard()
    restores.push(clip.restore)
    await user.click(await screen.findByRole("button", { name: "Copy table" }))
    await waitFor(() =>
      expect(clip.writeText).toHaveBeenCalledWith("Carrier\tGW\nsolar\t12\nwind\t112"),
    )
    expect(await screen.findByRole("button", { name: "Copied" })).toBeInTheDocument()
  })
})

describe("Add to report", () => {
  async function addToAlpha(http: FetchStub) {
    http.route(`/api/v1/reports/${REPORT_ID}/append` as const, {
      report: {
        id: REPORT_ID,
        name: "Alpha",
        slug: "alpha",
        markdown: "",
        created_at: "2026-08-01T10:00:00Z",
        updated_at: "2026-08-01T10:00:00Z",
        project_id: PROJECT.id,
        effective_role: "owner",
      },
      appended: true,
    })
    const user = userEvent.setup()
    await user.click(await screen.findByRole("button", { name: "Add to report" }))
    await user.click(await screen.findByRole("menuitem", { name: "Alpha" }))
    await waitFor(() => expect(appends(http)).toHaveLength(1))
    return appends(http)[0]
  }

  it("posts the table's markdown with bold text and a reference intact", async () => {
    const http = mount(
      'Intro\n\n| Name | GW |\n| --- | ---: |\n| :network{id="base.nc"} | **112** |\n',
    )
    expect((await addToAlpha(http)).body).toEqual({
      markdown: '| Name | GW |\n| --- | ---: |\n| :network{id="base.nc"} | **112** |',
    })
  })

  it("posts a quoted table without the quote marks", async () => {
    const http = mount("> | A | B |\n> | --- | --- |\n> | 1 | 2 |\n")
    expect((await addToAlpha(http)).body).toEqual({
      markdown: "| A | B |\n| --- | --- |\n| 1 | 2 |",
    })
  })

  it("offers a viewer Copy table only", async () => {
    mount(TABLE, "viewer")
    await screen.findByRole("button", { name: "Copy table" })
    await waitFor(() => expect(screen.queryByRole("button", { name: "Add to report" })).toBeNull())
  })

  it("is not offered for a raw HTML table, which a report shows as source", async () => {
    mount(`${TABLE}\n<table><tbody><tr><td>solar</td></tr></tbody></table>\n`)
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Copy table" })).toHaveLength(2),
    )
    expect(await screen.findAllByRole("button", { name: "Add to report" })).toHaveLength(1)
  })

  it("is not offered outside a project", async () => {
    mount(TABLE, "editor", false)
    await screen.findByRole("button", { name: "Copy table" })
    expect(screen.queryByRole("button", { name: "Add to report" })).toBeNull()
  })
})

describe("keyboard", () => {
  it("reaches Copy table and Add to report with Tab", async () => {
    mount(TABLE)
    const user = userEvent.setup()
    const copy = await screen.findByRole("button", { name: "Copy table" })
    const add = await screen.findByRole("button", { name: "Add to report" })
    for (let i = 0; i < 20 && document.activeElement !== copy; i++) await user.tab()
    expect(document.activeElement).toBe(copy)
    await user.tab()
    expect(document.activeElement).toBe(add)
  })
})

describe("answer table cells", () => {
  it("keeps colspan and rowspan of a raw HTML table", async () => {
    mount(
      '<table><thead><tr><th colspan="2">Totals</th></tr></thead><tbody><tr><td rowspan="2">solar</td><td>1</td></tr><tr><td>2</td></tr></tbody></table>\n',
    )
    expect(
      (await screen.findByRole("columnheader", { name: "Totals" })).getAttribute("colspan"),
    ).toBe("2")
    expect(screen.getByRole("cell", { name: "solar" }).getAttribute("rowspan")).toBe("2")
  })

  it("lets a right-aligned prose column wrap, still right-aligned", async () => {
    mount("| A | B |\n| ---: | --- |\n| a long sentence of prose | x |\n")
    const cell = await screen.findByRole("cell", { name: "a long sentence of prose" })
    expect(cell.style.textAlign).toBe("right")
    expect(cell.className).toContain("whitespace-normal")
  })
})
