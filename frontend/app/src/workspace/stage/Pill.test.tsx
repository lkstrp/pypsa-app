/**
 * The tab right-click menu with icons and the registry's shortcuts, following a rebind.
 */
import { act, fireEvent, screen, within } from "@testing-library/react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { formatBinding } from "@/lib/shortcuts/registry"
import { useShortcutStore } from "@/lib/shortcuts/store"
import { reportDoc } from "@/test/fixtures/documents"
import { renderApp, stubFetch } from "@/test/query-harness"
import { useLayoutStore } from "@/workspace/layout/store"
import { resetLayoutStore } from "@/workspace/layout/test-support"
import type { Group } from "@/workspace/layout/model"
import { Stage } from "./Stage"

vi.mock("@/features/reports/ReportTab", () => ({ default: () => <p>report pane</p> }))

const tabs = (...ids: string[]) =>
  ids.map((id) => ({ ref: { kind: "report" as const, id }, pinned: false, byAssistant: false }))

async function openMenu() {
  const http = stubFetch()
  for (const id of ["r1", "r2"])
    http.route(`/api/v1/projects/A/documents/${id}`, () =>
      reportDoc({ id, name: `Report ${id}`, project_id: "A" }),
    )
  resetLayoutStore()
  useLayoutStore.getState().setActiveProject("A")
  const g: Group = { id: "g1", tabs: tabs("r1", "r2"), active: 0, size: 100 }
  expect(useLayoutStore.getState().applyLink({ groups: [g] })).toBe(true)
  renderApp(<Stage empty={null} />, { stub: http })
  fireEvent.contextMenu((await screen.findAllByRole("tab"))[0])
  return screen.findByRole("menu")
}

beforeEach(() => useShortcutStore.setState({ overrides: {} }))

describe("tab right-click menu", () => {
  it("shows the Close shortcut and follows a rebind", async () => {
    const menu = await openMenu()
    const close = within(menu).getByRole("menuitem", { name: "Close" })
    expect(close).toHaveTextContent(formatBinding("Alt+W"))
    act(() => useShortcutStore.getState().setBinding("local", "tab.close", "Mod+Shift+X"))
    expect(close).toHaveTextContent(formatBinding("Mod+Shift+X"))
  })

  it("gives every item an icon", async () => {
    const menu = await openMenu()
    const items = within(menu).getAllByRole("menuitem")
    expect(items.length).toBeGreaterThanOrEqual(4)
    for (const item of items) expect(item.querySelector("svg")).not.toBeNull()
  })
})
