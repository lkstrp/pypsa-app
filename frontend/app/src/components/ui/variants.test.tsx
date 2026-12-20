/** The new variants of Card, Tabs, InputGroup and Item keep each component working. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { Avatar, AvatarFallback } from "./avatar"
import { Card, CardContent } from "./card"
import { InputGroup, InputGroupTextarea } from "./input-group"
import { EmptyMedia } from "./empty"
import { Item } from "./item"
import { Skeleton } from "./skeleton"
import { Tabs, TabsList, TabsTrigger } from "./tabs"

describe("variants", () => {
  it("renders card content in the surface and pop variants", () => {
    render(
      <>
        <Card variant="surface">
          <CardContent>surface body</CardContent>
        </Card>
        <Card variant="pop">
          <CardContent>pop body</CardContent>
        </Card>
      </>,
    )
    expect(screen.getByText("surface body")).toBeVisible()
    expect(screen.getByText("pop body")).toBeVisible()
  })

  it("renders the dock avatar with its initials", () => {
    render(
      <Avatar size="dock">
        <AvatarFallback>LK</AvatarFallback>
      </Avatar>,
    )
    expect(screen.getByText("LK")).toBeVisible()
  })

  it("gives only the default card the 24px radius", () => {
    render(
      <>
        <Card data-testid="default" />
        <Card data-testid="surface" variant="surface" />
      </>,
    )
    expect(screen.getByTestId("default")).toHaveClass("rounded-2xl")
    expect(screen.getByTestId("surface")).not.toHaveClass("rounded-2xl")
  })

  it.each(["pill", "nav"] as const)("switches tabs in the %s list", async (variant) => {
    const user = userEvent.setup()
    render(
      <Tabs defaultValue="a">
        <TabsList variant={variant}>
          <TabsTrigger value="a">One</TabsTrigger>
          <TabsTrigger value="b" data-preview="">
            Two
          </TabsTrigger>
        </TabsList>
      </Tabs>,
    )
    await user.click(screen.getByRole("tab", { name: "Two" }))
    expect(screen.getByRole("tab", { name: "Two" })).toHaveAttribute("aria-selected", "true")
  })

  it("accepts typing in the composer input group", async () => {
    const user = userEvent.setup()
    render(
      <InputGroup variant="composer">
        <InputGroupTextarea aria-label="msg" />
      </InputGroup>,
    )
    await user.type(screen.getByLabelText("msg"), "hi")
    expect(screen.getByLabelText("msg")).toHaveValue("hi")
  })

  it("keeps a green border and no ring while the composer is focused", () => {
    render(
      <InputGroup variant="composer" data-testid="g">
        <InputGroupTextarea aria-label="msg" />
      </InputGroup>,
    )
    const cls = screen.getByTestId("g").className
    const f = "has-[[data-slot=input-group-control]:focus-visible]:"
    expect(cls).toContain(`${f}border-[color-mix(in_oklab,var(--primary)_60%,var(--input))]`)
    expect(cls).toContain(`${f}ring-0`)
    expect(cls).not.toContain(`${f}ring-3`)
    expect(cls).not.toContain(`${f}border-ring`)
    expect(cls).toContain("has-[[data-slot][aria-invalid=true]]:border-destructive")
    expect(cls).toContain("shadow-composer")
  })

  it.each(["bubble", "row"] as const)("renders an item in the %s variant", (variant) => {
    render(<Item variant={variant}>content</Item>)
    expect(screen.getByText("content")).toBeVisible()
  })

  it("renders the ground skeleton", () => {
    render(<Skeleton variant="ground" data-testid="sk" />)
    expect(screen.getByTestId("sk")).toHaveAttribute("data-variant", "ground")
  })

  it("renders the round empty media", () => {
    render(
      <EmptyMedia variant="round">
        <svg data-testid="glyph" />
      </EmptyMedia>,
    )
    expect(screen.getByTestId("glyph")).toBeInTheDocument()
    expect(screen.getByTestId("glyph").parentElement).toHaveAttribute("data-variant", "round")
  })
})
