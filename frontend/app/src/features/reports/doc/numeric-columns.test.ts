/** Which report table columns read as numbers, and the `data-numeric` mark their cells carry. */
import { describe, expect, it } from "vitest"
import { newReportEditor } from "./editor"
import { isNumericCell } from "./numeric-columns"

describe("isNumericCell", () => {
  it.each(["1,234.5", "-3 %", "12 GW", "€40/MWh", "−0.2"])("accepts %s", (text) => {
    expect(isNumericCell(text)).toBe(true)
  })

  it.each(["Wind", "2030 target"])("rejects %s", (text) => {
    expect(isNumericCell(text)).toBe(false)
  })
})

const render = (md: string, editable = true) => {
  const editor = newReportEditor({ content: md, editable })
  const cells = [...editor.view.dom.querySelectorAll("tr")].map((tr) => [...tr.children])
  return { editor, cells }
}

describe("numeric report table columns", () => {
  it("marks the header and cells of a number column, not the text column", () => {
    const { editor, cells } = render(
      "| Tech | Cap |\n| --- | --- |\n| Wind | 12 GW |\n| Solar | 1,200 GW |\n",
    )
    expect(cells.map((r) => r[1].hasAttribute("data-numeric"))).toEqual([true, true, true])
    expect(cells.map((r) => r[0].hasAttribute("data-numeric"))).toEqual([false, false, false])
    editor.destroy()
  })

  it("does not mark a column with one text cell", () => {
    const { editor, cells } = render("| A | B |\n| --- | --- |\n| 1 | x |\n| 2 | tbd |\n")
    expect(cells.map((r) => r[1].hasAttribute("data-numeric"))).toEqual([false, false, false])
    editor.destroy()
  })

  it("ignores dash placeholders and marks the column in a read-only editor", () => {
    const { editor, cells } = render("| A |\n| --- |\n| 1 |\n| n/a |\n| — |\n", false)
    expect(cells.every((r) => r[0].hasAttribute("data-numeric"))).toBe(true)
    editor.destroy()
  })
})
