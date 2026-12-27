import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import { renderMarkdown } from "./markdown"

describe("renderMarkdown", () => {
  it("renders paragraphs, headings, lists and fenced code", () => {
    render(<>{renderMarkdown("# Title\n\nfirst\n\n1. a\n2. b\n\n```\nx = 1\n```")}</>)
    expect(screen.getByRole("heading", { name: "Title", level: 1 })).toBeInTheDocument()
    expect(screen.getByText("first").tagName).toBe("P")
    expect(screen.getAllByRole("listitem")).toHaveLength(2)
    expect(screen.getByText("x = 1").closest("pre")).not.toBeNull()
  })

  it("renders bold, italic and inline code as elements", () => {
    render(<>{renderMarkdown("**b** and *i* and `c`")}</>)
    expect(screen.getByText("b").tagName).toBe("STRONG")
    expect(screen.getByText("i").tagName).toBe("EM")
    expect(screen.getByText("c").tagName).toBe("CODE")
  })

  it("links only http and https", () => {
    render(<>{renderMarkdown("[ok](http://a.test) [no](javascript:alert(1)) [ftp](ftp://a.test)")}</>)
    expect(screen.getAllByRole("link")).toHaveLength(1)
    expect(screen.getByRole("link", { name: "ok" })).toHaveAttribute("href", "http://a.test")
  })

  it("keeps raw HTML as text", () => {
    const { container } = render(<>{renderMarkdown("<img src=x onerror=alert(1)> <b>hi</b>")}</>)
    expect(container.querySelector("img, b")).toBeNull()
    expect(container).toHaveTextContent("<img src=x onerror=alert(1)> <b>hi</b>")
  })

  it("keeps a list item's indented continuation lines and nested list inside it", () => {
    render(<>{renderMarkdown("1. first\n   wrapped\n   - nested\n     more\n2. second")}</>)
    const [first, nested, second] = screen.getAllByRole("listitem")
    expect(first.firstChild?.textContent).toBe("first\nwrapped")
    expect(first).toContainElement(nested)
    expect(nested.textContent).toBe("nested\nmore")
    expect(second.textContent).toBe("second")
    expect(document.querySelector("p")).toBeNull()
  })

  it("keeps the numbering running across a break in the list", () => {
    render(<>{renderMarkdown("1. a\n\n2. b\n\ntext\n\n3. c")}</>)
    expect(screen.getAllByRole("list").map((list) => list.getAttribute("start"))).toEqual(["1", "2", "3"])
  })

  it("keeps a fence with a blank line inside its list item", () => {
    render(<>{renderMarkdown("1. Run:\n   ```python\n   a = 1\n\n   b = 2\n   ```\n2. Next")}</>)
    const [first, second] = screen.getAllByRole("listitem")
    expect(first.querySelector("pre")?.textContent).toBe("a = 1\n\nb = 2")
    expect(second.textContent).toBe("Next")
  })

  it.each([
    ["a list item", "- ```python\n  x = 1\n\n  y = 2\n  ```\n\nAfter **text**"],
    ["a nested list item", "- a\n  - ```python\n    x = 1\n\n    y = 2\n    ```\n\nAfter **text**"],
  ])("ends a fence opened on the marker line of %s at its closing line", (_, text) => {
    const { container } = render(<>{renderMarkdown(text)}</>)
    expect([...container.querySelectorAll("li pre")].map((pre) => pre.textContent)).toEqual(["x = 1\n\ny = 2"])
    expect(container).not.toHaveTextContent("```")
    expect(screen.getByText("text").tagName).toBe("STRONG")
  })

  it("renders a fence never closed inside a list item as code to the end", () => {
    render(<>{renderMarkdown("1. Run:\n   ```\n   a = 1\n\n   b = 2")}</>)
    expect(screen.getByRole("listitem").querySelector("pre")?.textContent).toBe("a = 1\n\nb = 2")
  })
})
