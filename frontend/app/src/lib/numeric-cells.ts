/** Which table cells and columns read as numbers, for right-alignment in answers and reports. */

// Letter units stay short (`GW`, `MWh`) so a trailing word like `target` does not pass as one.
const UNIT = "(?:\\p{L}{1,4}(?!\\p{L})|[€$£/²³·])+"
const NUMBER = new RegExp(
  `^[+\\-−±]?[€$£]?\\d+(?:[,\u202f\u2009 ]\\d{3})*(?:[.,]\\d+)?(?:\\s*(?:%|${UNIT}))?$`,
  "u",
)
const EMPTY = /^(?:[-–—]|n\/a)?$/i

export function isNumericCell(text: string): boolean {
  return NUMBER.test(text.trim())
}

export function isEmptyCell(text: string): boolean {
  return EMPTY.test(text.trim())
}

/** Body cells of one column: a number somewhere, and nothing but numbers or empty placeholders. */
export function isNumericColumn(cells: string[]): boolean {
  let numeric = false
  for (const cell of cells) {
    const text = cell.trim()
    if (EMPTY.test(text)) continue
    if (!isNumericCell(text)) return false
    numeric = true
  }
  return numeric
}
