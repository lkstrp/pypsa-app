/** Whether every `)` closes an earlier `(` and none stays open, which markdown needs of a bare address. */
function hasBalancedParentheses(address: string): boolean {
  let depth = 0
  for (const char of address) {
    if (char === "(") depth++
    if (char === ")" && --depth < 0) return false
  }
  return depth === 0
}

/**
 * The `(address "title")` part of a markdown link or image, written so it parses back to the
 * same address and title. The address stays bare unless markdown needs it in `<...>`.
 */
export function markdownDestination(address: string, title: string): string {
  // Markdown drops a backslash before ASCII punctuation, and one at the end would escape the closer.
  const escaped = address.replace(/\\(?=[!-/:-@[-`{-~]|$)/g, "\\\\")
  const bare =
    !/[\s<>]/.test(address) && hasBalancedParentheses(address) && (address !== "" || title === "")
  const destination = bare ? escaped : `<${escaped.replace(/[<>]/g, "\\$&")}>`
  return title ? `(${destination} "${title.replace(/["\\]/g, "\\$&")}")` : `(${destination})`
}
