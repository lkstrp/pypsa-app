/** The chat-history popover on its own: the list, its search and keyboard highlight, and a row's Actions menu. */
import { act, screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { useEffect, useState } from "react"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { ChatHistoryPopover, type ChatHistorySession } from "./ChatHistoryPopover"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("the history list", () => {
  const DAY = 24 * 60 * 60 * 1000
  const at = (id: string, name: string, days: number): ChatHistorySession => ({
    id,
    name,
    updated_at: new Date(Date.now() - days * DAY).toISOString(),
  })
  const CHATS = [at("s1", "Grid capacity", 0), at("s2", "Cost curve", 1), at("s3", "Old", 400)]
  const onSelect = vi.fn()

  const openList = async (sessions = CHATS) => {
    renderApp(
      <ChatHistoryPopover
        sessions={sessions}
        activeId="s1"
        canEdit
        trigger={<button type="button">History</button>}
        onSelect={onSelect}
        onNewChat={() => {}}
      />,
      { stub: http },
    )
    expect(screen.queryByRole("listbox", { name: "Chats" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "History" }))
    return within(await screen.findByRole("listbox", { name: "Chats" }))
  }

  beforeEach(() => {
    onSelect.mockClear()
    useDialogStore.setState({ open: null })
  })

  it("groups the chats by day and marks only the current one", async () => {
    const list = await openList()
    expect(list.getAllByRole("group")).toHaveLength(3)
    expect(list.getByRole("group", { name: "Today" })).toHaveTextContent("Grid capacity")
    expect(list.getByRole("group", { name: "Yesterday" })).toHaveTextContent("Cost curve")
    const current = list.getByRole("option", { name: /Grid capacity/ })
    expect(current).toHaveAttribute("aria-selected", "true")
    expect(current).toHaveAttribute("aria-current", "true")
    const other = list.getByRole("option", { name: /Cost curve/ })
    expect(other).toHaveAttribute("aria-selected", "false")
    expect(other).not.toHaveAttribute("aria-current")
  })

  it("narrows by search, says when nothing matches and keeps the total in the footer", async () => {
    const list = await openList()
    expect(screen.getByText("All chats (3)")).toBeInTheDocument()
    const search = screen.getByRole("textbox", { name: "Search chats" })
    await userEvent.type(search, "cost")
    expect(list.getAllByRole("option")).toHaveLength(1)
    expect(list.getByRole("option", { name: /Cost curve/ })).toBeInTheDocument()
    expect(screen.getByText("All chats (3)")).toBeInTheDocument()
    await userEvent.type(search, " nothing")
    expect(screen.getByText("No chats match")).toBeInTheDocument()
  })

  it("picks the clicked chat and closes", async () => {
    const list = await openList()
    await userEvent.click(list.getByRole("option", { name: /Cost curve/ }))
    expect(onSelect).toHaveBeenCalledExactlyOnceWith("s2")
    await waitFor(() => expect(screen.queryByRole("listbox", { name: "Chats" })).toBeNull())
  })

  it("reads No chats yet when the project has none", async () => {
    await openList([])
    expect(screen.getByText("No chats yet")).toBeInTheDocument()
  })

  it("renames a row's chat from its Actions menu without picking it", async () => {
    http.route("/api/v1/agent/sessions/s2", {}, 200)
    await openList()
    await userEvent.click(screen.getByRole("button", { name: "Actions for Cost curve" }))
    await userEvent.click(await screen.findByRole("menuitem", { name: "Rename" }))
    const input = await screen.findByRole("textbox", { name: "Session name" })
    await userEvent.clear(input)
    await userEvent.type(input, "Renamed row{Enter}")
    await waitFor(() =>
      expect(http.requests.find((r) => r.method === "PATCH")).toMatchObject({
        path: "/api/v1/agent/sessions/s2",
        body: { name: "Renamed row" },
      }),
    )
    expect(onSelect).not.toHaveBeenCalled()
  })

  it("asks before deleting a row's chat, and closes behind the question", async () => {
    await openList()
    await userEvent.click(screen.getByRole("button", { name: "Actions for Cost curve" }))
    const menu = within(await screen.findByRole("menu"))
    const items = menu.getAllByRole("menuitem")
    expect(items.map((i) => i.textContent)).toEqual(["Rename", "Delete"])
    for (const item of items) expect(item.querySelector("svg")).not.toBeNull()
    // The destructive entry sits last, behind a separator.
    const separator = menu.getByRole("separator")
    const after = Node.DOCUMENT_POSITION_FOLLOWING
    expect(items[0]!.compareDocumentPosition(separator) & after).toBeTruthy()
    expect(separator.compareDocumentPosition(items[1]!) & after).toBeTruthy()

    await userEvent.click(items[1]!)
    expect(useDialogStore.getState().open).toEqual({
      kind: "delete-session",
      id: "s2",
      label: "Cost curve",
    })
    await waitFor(() => expect(screen.queryByRole("listbox", { name: "Chats" })).toBeNull())
    expect(onSelect).not.toHaveBeenCalled()
  })
})

describe("ChatHistoryPopover highlight", () => {
  const session = (id: string, name: string): ChatHistorySession => ({
    id,
    name,
    updated_at: "2025-01-01T00:00:00Z",
  })
  const S1 = session("s1", "Grid capacity")
  const S2 = session("s2", "Cost curve")
  const S3 = session("s3", "Cost model")
  const THREE = [S1, S2, S3]

  /** The Host's sessions setter, so a test can swap in a new array as a refetch would. */
  let setSessions: (sessions: ChatHistorySession[]) => void = () => {}
  let onSelect = vi.fn()

  function Host() {
    const [sessions, set] = useState<ChatHistorySession[]>(THREE)
    useEffect(() => {
      setSessions = set
    }, [])
    return (
      <ChatHistoryPopover
        sessions={sessions}
        activeId="s1"
        canEdit
        trigger={<button type="button">Grid capacity</button>}
        onSelect={onSelect}
        onNewChat={() => {}}
      />
    )
  }

  const openPopover = async () => {
    renderApp(<Host />, { stub: http })
    await userEvent.click(screen.getByText("Grid capacity"))
    return screen.findByRole("textbox", { name: "Search chats" })
  }

  const swap = (sessions: ChatHistorySession[]) => act(() => setSessions(sessions))

  beforeEach(() => {
    onSelect = vi.fn()
  })

  it("highlights the active chat on open", async () => {
    const search = await openPopover()
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("highlights the active chat when the search matches it", async () => {
    const search = await openPopover()
    await userEvent.type(search, "grid")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("highlights the first match when the search filters out the active chat", async () => {
    const search = await openPopover()
    await userEvent.type(search, "cost")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
  })

  it("highlights the active chat again after a close and reopen", async () => {
    await openPopover()
    await userEvent.keyboard("{ArrowDown}{Escape}")
    await userEvent.click(screen.getByText("Grid capacity"))

    const search = await screen.findByRole("textbox", { name: "Search chats" })
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
  })

  it("drops a pick made under an earlier search when the search changes back", async () => {
    const search = await openPopover()
    await userEvent.type(search, "cost")
    await userEvent.keyboard("{ArrowDown}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.type(search, "x{Backspace}")

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
  })

  it("keeps the highlight on its chat when a session is renamed", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}{ArrowDown}")
    swap([{ ...S1, name: "Grid capacity 2030" }, S2, S3])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s3")
  })

  it("keeps the highlight on its chat when the list is reordered, and moves from its new row", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}{ArrowDown}")
    swap([S3, S1, S2])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{ArrowUp}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s3")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s3")
  })

  it("falls back to the active chat when the highlighted one leaves the list", async () => {
    const search = await openPopover()
    await userEvent.keyboard("{ArrowDown}")
    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s2")
    swap([S1, S3])

    expect(search).toHaveAttribute("aria-activedescendant", "chat-history-option-s1")
    await userEvent.keyboard("{Enter}")
    expect(onSelect).toHaveBeenCalledWith("s1")
  })
})
