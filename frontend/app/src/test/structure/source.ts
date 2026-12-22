/** String literal contents of a source, comments skipped. A quote left open at a line end is dropped. */
export function stringLiterals(text: string): string[] {
  const out: string[] = []
  let i = 0
  while (i < text.length) {
    const c = text[i]
    if (c === "/" && text[i + 1] === "/") {
      while (i < text.length && text[i] !== "\n") i++
    } else if (c === "/" && text[i + 1] === "*") {
      const end = text.indexOf("*/", i + 2)
      i = end < 0 ? text.length : end + 2
    } else if (c === '"' || c === "'" || c === "`") {
      let j = i + 1
      while (j < text.length && text[j] !== c && (c === "`" || text[j] !== "\n")) {
        j += text[j] === "\\" ? 2 : 1
      }
      if (text[j] === c) out.push(text.slice(i + 1, j))
      i = text[j] === c ? j + 1 : i + 1
    } else i++
  }
  return out
}
