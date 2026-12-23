/** The new variants of Card, Tabs, InputGroup and Item keep each component working. */
import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import { Badge } from "./badge"
import { Avatar, AvatarFallback } from "./avatar"
import { Card, CardContent } from "./card"
import { InputGroup, InputGroupTextarea } from "./input-group"
import { Empty, EmptyMedia, EmptyTitle } from "./empty"
import { Item } from "./item"
import { Skeleton } from "./skeleton"
import { Surface } from "./surface"
import { Table, TableBody, TableCell, TableRow } from "./table"
import { Swatch } from "./swatch"
import { Tabs, TabsList, TabsTrigger } from "./tabs"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "./dropdown-menu"
import { MenuShortcut } from "@/lib/shortcuts/ShortcutKbd"
import { formatBinding } from "@/lib/shortcuts/registry"
import { useShortcutStore } from "@/lib/shortcuts/store"
import { act } from "@testing-library/react"
import { SearchIcon, TrashIcon } from "lucide-react"

describe("variants", () => {
  it("renders a Badge with no variant as the secondary badge", () => {
    render(
      <>
        <Badge>plain</Badge>
        <Badge variant="secondary">secondary</Badge>
      </>,
    )
    expect(screen.getByText("plain").className).toBe(screen.getByText("secondary").className)
  })

  it("renders card content in the settings variant", () => {
    render(
      <Card variant="settings">
        <CardContent>settings body</CardContent>
      </Card>,
    )
    expect(screen.getByText("settings body")).toBeVisible()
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
        <Card data-testid="settings" variant="settings" />
      </>,
    )
    expect(screen.getByTestId("default")).toHaveClass("rounded-2xl")
    expect(screen.getByTestId("settings")).not.toHaveClass("rounded-2xl")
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

  it.each(["menu", "panel"] as const)(
    "renders a %s-tier item with its icon, label and shortcut",
    async (tier) => {
      const user = userEvent.setup()
      render(
        <DropdownMenu>
          <DropdownMenuTrigger>open</DropdownMenuTrigger>
          <DropdownMenuContent>
            <DropdownMenuItem tier={tier}>
              <SearchIcon data-testid="icon" />
              Find
              <MenuShortcut id="palette.open" />
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>,
      )
      await user.click(screen.getByText("open"))
      expect(await screen.findByRole("menuitem", { name: /Find/ })).toBeVisible()
      expect(screen.getByTestId("icon")).toBeVisible()
      expect(screen.getByText(formatBinding("Mod+K"))).toBeVisible()
    },
  )

  it("keeps a destructive item clickable", async () => {
    const user = userEvent.setup()
    let hit = false
    render(
      <DropdownMenu>
        <DropdownMenuTrigger>open</DropdownMenuTrigger>
        <DropdownMenuContent variant="panel">
          <DropdownMenuItem variant="destructive" onClick={() => (hit = true)}>
            <TrashIcon />
            Delete
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    )
    await user.click(screen.getByText("open"))
    await user.click(await screen.findByRole("menuitem", { name: "Delete" }))
    expect(hit).toBe(true)
  })

  it("shows the rebound shortcut label and nothing when unbound", () => {
    render(<MenuShortcut id="palette.open" />)
    expect(screen.getByText(formatBinding("Mod+K"))).toBeVisible()
    act(() => useShortcutStore.getState().setBinding("local", "palette.open", "Mod+Shift+K"))
    expect(screen.getByText(formatBinding("Mod+Shift+K"))).toBeVisible()
    act(() => useShortcutStore.getState().setBinding("local", "palette.open", ""))
    expect(document.querySelector('[data-slot="menu-shortcut"]')).toBeNull()
  })

  it("marks the current panel item with aria-current", () => {
    render(
      <Item variant="panel" aria-current="true">
        here
      </Item>,
    )
    expect(screen.getByText("here")).toHaveAttribute("aria-current", "true")
  })

  it.each(["float", "float-pill", "hit", "actions"] as const)(
    "renders content in the %s surface",
    (variant) => {
      render(<Surface variant={variant}>content</Surface>)
      expect(screen.getByText("content")).toBeVisible()
      expect(screen.getByText("content")).toHaveAttribute("data-variant", variant)
    },
  )

  it("renders a table row in the ground variant with its cells", () => {
    render(
      <Table>
        <TableBody>
          <TableRow variant="ground">
            <TableCell>ground cell</TableCell>
          </TableRow>
        </TableBody>
      </Table>,
    )
    expect(screen.getByRole("cell", { name: "ground cell" })).toBeVisible()
  })

  it("renders a button as a hit row that can be clicked", async () => {
    const onClick = vi.fn()
    render(
      <Surface variant="hit" render={<button type="button" />} onClick={onClick}>
        Bus 1
      </Surface>,
    )
    await userEvent.click(screen.getByRole("button", { name: "Bus 1" }))
    expect(onClick).toHaveBeenCalledOnce()
  })

  it("renders an empty state inside the float surface", () => {
    render(
      <Surface variant="float" render={<Empty variant="float" />}>
        <EmptyTitle>No layers yet</EmptyTitle>
      </Surface>,
    )
    expect(screen.getByText("No layers yet")).toBeVisible()
  })

  it("renders the ramp swatch with its gradient", () => {
    render(<Swatch variant="ramp" color="linear-gradient(red, blue)" data-testid="ramp" />)
    expect(screen.getByTestId("ramp").style.getPropertyValue("--ramp")).toBe(
      "linear-gradient(red, blue)",
    )
  })
})
