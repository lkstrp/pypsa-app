import { render, screen } from "@testing-library/react"
import { describe, expect, it } from "vitest"
import {
  ShellCard,
  ShellCardBody,
  ShellCardHeader,
  ShellCardPath,
  ShellCardTitle,
} from "@/components/ui/shell-card"

describe("ShellCard", () => {
  it("renders the header row before the body", () => {
    render(
      <ShellCard header={<ShellCardHeader actions={<button>act</button>}>tabs</ShellCardHeader>}>
        <ShellCardBody>content</ShellCardBody>
      </ShellCard>,
    )
    const header = document.querySelector("[data-slot=shell-card-header]")!
    const body = screen.getByText("content")
    expect(header.compareDocumentPosition(body) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(header).toHaveTextContent("tabs")
    expect(screen.getByText("act")).toBeInTheDocument()
  })

  it("is a card to its descendants while it floats", () => {
    render(<ShellCard surface="floating">content</ShellCard>)
    expect(screen.getByText("content")).toHaveAttribute("data-surface", "card")
  })

  it("renders a path with the last segment emphasised", () => {
    render(<ShellCardPath segments={["Admin", "Users"]} />)
    const nav = screen.getByRole("navigation", { name: "Breadcrumb" })
    expect(nav).toHaveTextContent("AdminUsers")
    expect(screen.getByRole("heading", { level: 1, name: "Users" })).toHaveClass(
      "font-medium",
      "text-foreground",
    )
    expect(screen.getByText("Admin")).toHaveClass("text-muted-foreground")
    expect(nav.querySelectorAll("svg")).toHaveLength(1)
  })

  it("renders the title as an h1", () => {
    render(<ShellCardTitle>Projects</ShellCardTitle>)
    expect(screen.getByRole("heading", { level: 1, name: "Projects" })).toBeInTheDocument()
  })
})
