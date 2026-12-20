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
})
