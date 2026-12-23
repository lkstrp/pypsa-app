import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import type { QueryClient } from "@tanstack/react-query"
import { beforeEach, describe, expect, it, vi } from "vitest"
import type { DocumentVersion } from "@/lib/api/types"
import { useActiveSessions } from "@/features/assistant/sessions"
import { reportDoc, versionInfo } from "@/test/fixtures/documents"
import { renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { documentKeys } from "@/lib/api/queries"
import { DocumentHistory } from "./DocumentHistory"

const DOCS = "/api/v1/projects/p1/documents/r1"
let http: FetchStub
let client: QueryClient

const alice = { id: "u1", username: "alice", avatar_url: null }
const versions = (chat: DocumentVersion["chat"] = null): DocumentVersion[] => [
  versionInfo(7, { author: alice, by_assistant: true, chat }),
  versionInfo(4, { author: alice }),
  versionInfo(1, { author: { id: "u2", username: "bob", avatar_url: null } }),
]

const setup = (props: Partial<Parameters<typeof DocumentHistory>[0]> = {}, list = versions()) => {
  http.route(`${DOCS}/versions`, list)
  http.route(`${DOCS}/versions/4/restore`, reportDoc({ version: 8 }))
  client = renderApp(<DocumentHistory projectId="p1" documentId="r1" canRestore {...props} />, {
    stub: http,
  }).client
}

beforeEach(() => {
  http = stubFetch()
  useActiveSessions.setState({ activeSessions: {}, focusMessage: {} })
})

describe("DocumentHistory", () => {
  it("lists the versions newest first and keeps gaps in the numbers", async () => {
    setup()
    const items = await screen.findAllByRole("listitem")
    expect(items.map((li) => within(li).getByText(/^Version \d+/).textContent)).toEqual([
      "Version 7",
      "Version 4",
      "Version 1",
    ])
    expect(within(items[0]).getByText(/with the assistant/)).toBeTruthy()
    expect(within(items[0]).queryByRole("button", { name: "Restore" })).toBeNull()
    expect(screen.getAllByRole("button", { name: "Restore" })).toHaveLength(2)
  })

  it("flushes first, then restores the chosen version", async () => {
    const order: string[] = []
    const beforeRestore = vi.fn(async () => {
      order.push(`flush:${http.requests.filter((r) => r.method === "POST").length}`)
      return true
    })
    setup({ beforeRestore })
    const items = await screen.findAllByRole("listitem")
    await userEvent.click(within(items[1]).getByRole("button", { name: "Restore" }))
    await waitFor(() =>
      expect(http.requests.some((r) => r.path === `${DOCS}/versions/4/restore`)).toBe(true),
    )
    expect(order).toEqual(["flush:0"])
  })

  it("does not restore when the flush fails", async () => {
    setup({ beforeRestore: async () => false })
    const items = await screen.findAllByRole("listitem")
    await userEvent.click(within(items[1]).getByRole("button", { name: "Restore" }))
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Restore" })).toHaveLength(2))
    expect(http.requests.some((r) => r.method === "POST")).toBe(false)
    expect(toasts()).toEqual([
      expect.objectContaining({ kind: "warning", message: expect.stringMatching(/not saved/i) }),
    ])
  })

  it("shows the error text when the first load fails, instead of throwing", async () => {
    http.route(`${DOCS}/versions`, { detail: "boom" }, 500)
    renderApp(<DocumentHistory projectId="p1" documentId="r1" canRestore />, { stub: http })
    expect(await screen.findByText("History could not be loaded")).toBeTruthy()
  })

  it("keeps the loaded list when a background refetch fails", async () => {
    setup()
    await screen.findAllByRole("listitem")
    http.route(`${DOCS}/versions`, { detail: "boom" }, 500)
    await client.invalidateQueries({ queryKey: documentKeys.versions("r1") })
    await waitFor(() =>
      expect(client.getQueryState(documentKeys.versions("r1"))?.status).toBe("error"),
    )
    expect(screen.getAllByRole("listitem")).toHaveLength(3)
    expect(screen.queryByText("History could not be loaded")).toBeNull()
  })

  it("shows a viewer no Restore", async () => {
    setup({ canRestore: false })
    await screen.findAllByRole("listitem")
    expect(screen.queryByRole("button", { name: "Restore" })).toBeNull()
  })

  it("shows the origin as text without the ids", async () => {
    setup({}, versions({ by: "carol" }))
    expect(await screen.findByText("from a chat by carol")).toBeTruthy()
    expect(screen.queryByRole("button", { name: "from a chat by carol" })).toBeNull()
  })

  it("keeps the origin of an older version on its row", async () => {
    setup({}, [versionInfo(8, { author: alice }), ...versions({ by: "carol" })])
    const items = await screen.findAllByRole("listitem")
    expect(within(items[1]).getByText("from a chat by carol")).toBeTruthy()
    expect(screen.getAllByText("from a chat by carol")).toHaveLength(1)
  })

  it("makes the origin a button that selects the session and focuses the message", async () => {
    setup({}, versions({ by: "carol", session_id: "s1", message_id: "m9" }))
    await userEvent.click(await screen.findByRole("button", { name: "from a chat by carol" }))
    expect(useActiveSessions.getState().activeSessions).toEqual({ p1: "s1" })
    expect(useActiveSessions.getState().focusMessage).toEqual({
      p1: { sessionId: "s1", messageId: "m9" },
    })
  })

  it("tells the host when the origin was opened", async () => {
    const onOriginOpened = vi.fn()
    setup({ onOriginOpened }, versions({ by: "carol", session_id: "s1", message_id: "m9" }))
    await userEvent.click(await screen.findByRole("button", { name: "from a chat by carol" }))
    expect(onOriginOpened).toHaveBeenCalledOnce()
  })
})
