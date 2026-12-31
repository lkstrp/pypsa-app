/**
 * The backend access editor: a switch for "every member" and a checked set of
 * users behind it, saved together in one PUT. Listed users come from the backend
 * itself, the rest from the server's user pages.
 */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { adminKeys } from "@/lib/api/queries"
import type { BackendResponse, UserListResponse, UserResponse } from "@/lib/api/types"
import {
  apiRequests,
  renderApp,
  stubFetch,
  testQueryClient,
  type FetchStub,
  type RecordedRequest,
} from "@/test/query-harness"
import { BackendAllowlistDialog } from "./BackendAllowlistDialog"

const BACKENDS = "/api/v1/admin/backends"
const USERS = "/api/v1/admin/users"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const user = (id: string, username: string): UserResponse => ({
  id,
  username,
  email: `${username}@example.org`,
  role: "member",
  status: "active",
  created_at: "2026-01-01T00:00:00Z",
  last_login: null,
  no_limit: false,
})

const ALICE = user("u1", "alice")
const BOB = user("u2", "bob")
const CAROL = user("u3", "carol")
/** Sorts after the page the server returns. */
const ZOE = user("u9", "zoe")

const backend = (
  listed: UserResponse[] = [],
  overrides: Partial<BackendResponse> = {},
): BackendResponse => ({
  id: "b1",
  name: "backend-b1",
  is_active: true,
  restricted: true,
  signup_closed: false,
  open_to_members: false,
  priced: true,
  allowlist_users: listed.map(({ id, username, email }) => ({
    id,
    username,
    email: email ?? null,
  })),
  created_at: "2026-01-01T00:00:00Z",
  ...overrides,
})

const page = (data: UserResponse[], total = data.length): UserListResponse => ({
  data,
  meta: { count: data.length, limit: 200, offset: 0, total },
})

describe("BackendAllowlistDialog", () => {
  const setup = (row: BackendResponse, client = testQueryClient()) => {
    if (!http.hasRoute(BACKENDS)) http.route(BACKENDS, [row])
    if (!http.hasRoute(USERS)) http.route(USERS, page([ALICE, BOB, CAROL]))
    http.route(`${BACKENDS}/b1/allowlist`, row, 200)
    const onOpenChange = vi.fn()
    renderApp(
      <BackendAllowlistDialog
        request={{ kind: "backend-allowlist", id: "b1", label: "backend-b1" }}
        onOpenChange={onOpenChange}
      />,
      { stub: http, client },
    )
    return { onOpenChange }
  }

  // A row's label holds the username and the email, so its name starts with the username.
  const named = (username: string) => ({ name: new RegExp(`^${username}`) })
  const checkbox = (username: string) => screen.findByRole("checkbox", named(username))
  const openSwitch = () => screen.findByRole("switch", { name: "Open to every member" })
  const search = (text: string) => userEvent.type(screen.getByLabelText("Search users"), text)
  const save = () => userEvent.click(screen.getByRole("button", { name: "Save access" }))
  const puts = () => apiRequests(http).filter((r) => r.method === "PUT")
  const savedBody = async () => {
    await waitFor(() => expect(puts()).toHaveLength(1))
    return puts()[0].body as { restricted: boolean; user_ids: string[] }
  }

  it("saves a newly checked user beside the listed ones", async () => {
    const { onOpenChange } = setup(backend([ALICE]))
    await userEvent.click(await checkbox("carol"))
    await save()

    expect(await savedBody()).toEqual({ restricted: true, user_ids: ["u1", "u3"] })
    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
  })

  it("lists checked users first, ahead of the server's page", async () => {
    setup(backend([CAROL]))
    await checkbox("alice")

    const names = screen.getAllByRole("checkbox").map((box) => box.getAttribute("aria-label"))
    expect(names).toEqual(["carol", "alice", "bob"])
  })

  it("keeps a row in place when it is checked", async () => {
    setup(backend())
    await userEvent.click(await checkbox("carol"))

    expect(await checkbox("carol")).toBeChecked()
    const names = screen.getAllByRole("checkbox").map((box) => box.getAttribute("aria-label"))
    expect(names).toEqual(["alice", "bob", "carol"])
  })

  it("shows and removes a listed user the user page does not hold", async () => {
    http.route(USERS, page([ALICE, BOB], 250))
    setup(backend([ALICE, ZOE]))

    await userEvent.click(await checkbox("zoe"))
    expect(await checkbox("zoe")).not.toBeChecked()
    await save()

    expect(await savedBody()).toEqual({ restricted: true, user_ids: ["u1"] })
  })

  it("searches on the server and keeps a user found there once checked", async () => {
    http.route(USERS, ({ url }: RecordedRequest) =>
      new URL(url).searchParams.has("filter_q") ? page([ZOE]) : page([ALICE, BOB], 250),
    )
    setup(backend())
    await checkbox("alice")
    expect(screen.getByText(/first 2 of 250 users/)).toBeInTheDocument()

    await search("zoe@")
    await userEvent.click(await checkbox("zoe"))
    expect(screen.queryByRole("checkbox", named("alice"))).not.toBeInTheDocument()
    const filters = apiRequests(http)
      .filter((r) => r.path === USERS)
      .map((r) => new URL(r.url).searchParams.get("filter_q"))
    expect(filters).toEqual([null, JSON.stringify({ type: "text", value: "zoe@" })])

    await userEvent.clear(screen.getByLabelText("Search users"))
    expect(await checkbox("alice")).toBeInTheDocument()
    expect(await checkbox("zoe")).toBeChecked()
  })

  it("narrows the listed users by email too", async () => {
    http.route(USERS, ({ url }: RecordedRequest) =>
      new URL(url).searchParams.has("filter_q") ? page([CAROL]) : page([ALICE, BOB, CAROL]),
    )
    setup(backend([ALICE, CAROL]))
    await checkbox("alice")

    await search("carol@")

    expect(await checkbox("carol")).toBeChecked()
    expect(screen.queryByRole("checkbox", named("alice"))).not.toBeInTheDocument()
    expect(screen.queryByRole("checkbox", named("bob"))).not.toBeInTheDocument()
  })

  it("Clear all then Save keeps the backend closed with an empty list", async () => {
    setup(backend([ALICE, BOB]))
    await checkbox("alice")

    await userEvent.click(screen.getByRole("button", { name: "Clear all" }))
    expect(await checkbox("alice")).not.toBeChecked()
    expect(await checkbox("bob")).not.toBeChecked()
    expect(screen.getByText("Admins only")).toBeInTheDocument()
    await save()

    expect(await savedBody()).toEqual({ restricted: true, user_ids: [] })
  })

  it("opening the backend hides the list and still saves it", async () => {
    setup(backend([ALICE]))
    await checkbox("alice")

    await userEvent.click(await openSwitch())
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument()
    await save()

    expect(await savedBody()).toEqual({ restricted: false, user_ids: ["u1"] })
  })

  it("closing an open backend brings its list back", async () => {
    setup(backend([ALICE], { restricted: false, open_to_members: true }))
    const control = await openSwitch()
    expect(control).toBeChecked()
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument()

    await userEvent.click(control)
    expect(await checkbox("alice")).toBeChecked()
    await save()

    expect(await savedBody()).toEqual({ restricted: true, user_ids: ["u1"] })
  })

  it("under open sign-up shows the list and can keep the backend closed afterwards", async () => {
    setup(backend([ALICE], { restricted: false, signup_closed: true }))
    await userEvent.click(await checkbox("bob"))

    const control = await openSwitch()
    expect(control).toBeChecked()
    expect(control).toHaveAccessibleDescription("Applies once open sign-up is off.")
    await userEvent.click(control)
    expect(await checkbox("bob")).toBeChecked()
    await save()

    expect(await savedBody()).toEqual({ restricted: true, user_ids: ["u1", "u2"] })
  })

  it("seeds from the fetch on opening, never from the cache", async () => {
    let answer: (rows: BackendResponse[]) => void = () => {}
    http.route(BACKENDS, () => new Promise((resolve) => (answer = resolve)))
    const client = testQueryClient()
    client.setQueryDefaults(adminKeys.backends(), { gcTime: Infinity })
    client.setQueryData(adminKeys.backends(), [backend([ALICE, BOB])])
    setup(backend(), client)

    await waitFor(() => expect(apiRequests(http).some((r) => r.path === BACKENDS)).toBe(true))
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Save access" })).toBeDisabled()

    answer([backend([BOB])])
    expect(await checkbox("bob")).toBeChecked()
    expect(await checkbox("alice")).not.toBeChecked()
  })

  it("a failed fetch shows its error, blocks Save and can be retried", async () => {
    http.route(BACKENDS, { detail: "Database is away" }, 503)
    const client = testQueryClient()
    client.setQueryDefaults(adminKeys.backends(), { gcTime: Infinity })
    client.setQueryData(adminKeys.backends(), [backend([ALICE])])
    setup(backend(), client)

    const alert = await screen.findByRole("alert")
    expect(alert).toHaveTextContent("Database is away")
    expect(screen.queryByRole("checkbox")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Save access" })).toBeDisabled()

    http.route(BACKENDS, [backend([BOB])])
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }))
    expect(await checkbox("bob")).toBeChecked()
  })

  it("a failed search keeps the edits and shows its error", async () => {
    setup(backend([ALICE]))
    await userEvent.click(await checkbox("bob"))

    http.route(USERS, { detail: "Search is away" }, 503)
    await search("bo")

    expect(await screen.findByRole("alert")).toHaveTextContent("Search is away")
    expect(await checkbox("bob")).toBeChecked()
  })
})
