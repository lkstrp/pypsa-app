/**
 * Deleting a user removes their memberships and chats. Content they created
 * elsewhere stays, unattributed. A project they own alone refuses the delete
 * with a 409. These tests pin that wording and the refusal path.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { DeleteSessionConfirm, DeleteUserConfirm } from "./confirms"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/admin/users/u1", { message: "deleted" }, 200)
  http.route("/api/v1/agent/sessions/s1", null, 204)
  http.route("/api/v1/admin/sessions/s1", null, 204)
})

const setup = () => {
  const onOpenChange = vi.fn()
  renderApp(
    <DeleteUserConfirm
      request={{ kind: "delete-user", id: "u1", label: "maggie" }}
      onOpenChange={onOpenChange}
    />,
    { stub: http },
  )
  return { onOpenChange }
}

const deleted = () => apiRequests(http).find((r) => r.method === "DELETE")

describe("DeleteUserConfirm", () => {
  it("states what goes and stays, and deletes on confirm", async () => {
    const { onOpenChange } = setup()
    expect(screen.getByText(/memberships and chats are removed/)).toBeInTheDocument()
    expect(screen.getByText(/transferred or deleted/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Delete user" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/users/u1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("renders the sole-owner refusal detail verbatim on a 409", async () => {
    setup()
    http.route("/api/v1/admin/users/u1", { detail: "User still owns 2 project(s)" }, 409)

    await userEvent.click(screen.getByRole("button", { name: "Delete user" }))
    expect(await screen.findByRole("alert")).toHaveTextContent("User still owns 2 project(s)")
    expect(screen.getByRole("button", { name: "Delete user" })).toBeEnabled()
    expect(screen.getByRole("button", { name: "Keep user" })).toBeEnabled()
  })
})

describe("DeleteSessionConfirm", () => {
  const setupSession = (admin?: boolean) => {
    const onOpenChange = vi.fn()
    renderApp(
      <DeleteSessionConfirm
        request={{ kind: "delete-session", id: "s1", label: "Grid study", admin }}
        onOpenChange={onOpenChange}
      />,
      { stub: http },
    )
    return { onOpenChange }
  }

  it("names the chat and deletes through the user endpoint once confirmed, without admin", async () => {
    const { onOpenChange } = setupSession()
    expect(screen.getByText("Delete chat?")).toBeInTheDocument()
    expect(
      screen.getByText(/“Grid study” and its messages are removed permanently/),
    ).toBeInTheDocument()
    expect(deleted()).toBeUndefined()

    await userEvent.click(screen.getByRole("button", { name: "Delete chat" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/agent/sessions/s1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("deletes through the admin endpoint when admin is true", async () => {
    const { onOpenChange } = setupSession(true)
    expect(deleted()).toBeUndefined()

    await userEvent.click(screen.getByRole("button", { name: "Delete chat" }))
    await waitFor(() => expect(deleted()?.path).toBe("/api/v1/admin/sessions/s1"))
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })
})
