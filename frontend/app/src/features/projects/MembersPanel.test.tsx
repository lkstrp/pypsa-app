/** The membership panel, with its owner controls and two-step add flow. */
import { screen, waitFor, within } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { ProjectResponse, UserPublicResponse } from "@/lib/api/types"
import { ME, apiRequests, renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { MembersPanel } from "./MembersPanel"

const PROJECT_ID = "p1"

const PROJECT: ProjectResponse = {
  id: PROJECT_ID,
  name: "Nordics",
  description: null,
  effective_role: "owner",
  instance_visible: false,
  via_admin: false,
  path_missing: false,
  name_is_default: false,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-01T00:00:00Z",
}

const ALICE: UserPublicResponse = { id: "u1", username: "alice", avatar_url: null }
const BOB: UserPublicResponse = { id: "u2", username: "bob", avatar_url: null }
const CAROL: UserPublicResponse = { id: "u3", username: "carol", avatar_url: null }

const MEMBERS = {
  data: [
    { created_at: "2026-01-01T00:00:00Z", role: "owner" as const, user: ALICE },
    { created_at: "2026-01-02T00:00:00Z", role: "viewer" as const, user: BOB },
  ],
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const renderPanel = (project: ProjectResponse = PROJECT) => {
  http.route(`/api/v1/projects/${PROJECT_ID}/members`, MEMBERS)
  renderApp(<MembersPanel project={project} />, {
    stub: http,
    auth: { me: ME, version: { sharing: { instance_visible: true } } },
  })
}

describe("MembersPanel roles", () => {
  it("shows a viewer role badges and a You badge on their own row, no controls", async () => {
    renderPanel({ ...PROJECT, effective_role: "viewer" })
    await screen.findByText("alice")
    expect(screen.getByText("Owner")).toBeInTheDocument()
    expect(screen.getByText("Viewer")).toBeInTheDocument()
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: /remove/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Full username or email")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Find" })).not.toBeInTheDocument()

    // ME is alice (u1), whose row carries the owner role.
    const alice = screen.getByText("alice").closest("li")!
    const bob = screen.getByText("bob").closest("li")!
    // The badge needs the viewer, read after the version settles.
    expect(await within(alice).findByText("You")).toBeInTheDocument()
    expect(within(alice).getByText("Owner")).toBeInTheDocument()
    expect(within(bob).queryByText("You")).not.toBeInTheDocument()
  })

  it("lets an owner change any role, Owner included, via PATCH and remove a member via DELETE", async () => {
    http.route(`/api/v1/projects/${PROJECT_ID}/members/u2`, (request) =>
      request.method === "PATCH" ? { ...MEMBERS.data[1], role: "editor" } : null,
    )
    renderPanel()
    await screen.findByText("bob")
    expect(screen.getByRole("combobox", { name: "Role for alice" })).toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Remove alice" })).toBeInTheDocument()

    await userEvent.click(screen.getByRole("combobox", { name: "Role for bob" }))
    const owner = await screen.findByRole("option", { name: "Owner" })
    expect(owner).not.toHaveAttribute("aria-disabled")
    await userEvent.click(screen.getByRole("option", { name: "Editor" }))
    await waitFor(() => {
      const patch = apiRequests(http).find(
        (r) => r.method === "PATCH" && r.path === `/api/v1/projects/${PROJECT_ID}/members/u2`,
      )
      expect(patch?.body).toEqual({ role: "editor" })
    })

    await userEvent.click(screen.getByRole("button", { name: "Remove bob" }))
    await waitFor(() =>
      expect(
        apiRequests(http).some(
          (r) => r.method === "DELETE" && r.path === `/api/v1/projects/${PROJECT_ID}/members/u2`,
        ),
      ).toBe(true),
    )
  })
})

describe("MembersPanel add flow", () => {
  const LOOKUP = `/api/v1/projects/${PROJECT_ID}/members/lookup`
  const ADD = `/api/v1/projects/${PROJECT_ID}/members`
  const NOBODY = "Nobody found with this name or address."
  const FOUND_CAROL = { user: { ...CAROL, email: null } }

  const lookups = () => apiRequests(http).filter((r) => r.path === LOOKUP)
  const posts = () => apiRequests(http).filter((r) => r.method === "POST" && r.path === ADD)
  const field = () => screen.getByLabelText("Full username or email")

  const find = async (text: string) => {
    await screen.findByText("alice")
    await userEvent.type(field(), text)
    await userEvent.click(screen.getByRole("button", { name: "Find" }))
  }

  it("asks nothing while typing, and Find sends the trimmed text once", async () => {
    http.route(LOOKUP, FOUND_CAROL)
    renderPanel()
    await screen.findByText("alice")

    await userEvent.type(field(), "  carol ")
    expect(lookups()).toHaveLength(0)

    await userEvent.click(screen.getByRole("button", { name: "Find" }))
    await screen.findByText("carol")
    expect(lookups()).toHaveLength(1)
    expect(new URL(lookups()[0]!.url).searchParams.get("q")).toBe("carol")
  })

  it("finds on Enter and holds the input while the request runs", async () => {
    let answer: (body: unknown) => void = () => {}
    http.route(LOOKUP, () => new Promise((resolve) => (answer = resolve)))
    renderPanel()
    await screen.findByText("alice")

    await userEvent.type(field(), "carol{Enter}")
    await waitFor(() => expect(field()).toBeDisabled())
    answer(FOUND_CAROL)

    await screen.findByRole("button", { name: "Add member" })
    expect(field()).toBeEnabled()
  })

  it("shows who was found before any POST, then adds them with the chosen role", async () => {
    http.route(LOOKUP, FOUND_CAROL)
    renderPanel()
    await find("carol")

    expect(await screen.findByText("carol")).toBeInTheDocument()
    expect(screen.getByRole("combobox", { name: "Role to add" })).toHaveTextContent("Viewer")
    expect(posts()).toHaveLength(0)

    await userEvent.click(screen.getByRole("combobox", { name: "Role to add" }))
    await userEvent.click(await screen.findByRole("option", { name: "Editor" }))
    http.route(ADD, (request) =>
      request.method === "POST"
        ? { created_at: "2026-01-03T00:00:00Z", role: "editor", user: CAROL }
        : MEMBERS,
    )
    await userEvent.click(screen.getByRole("button", { name: "Add member" }))

    await waitFor(() => expect(posts()[0]?.body).toEqual({ user_id: "u3", role: "editor" }))
    await waitFor(() => expect(field()).toHaveValue(""))
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
    await userEvent.type(field(), "carol{Enter}")
    expect(await screen.findByRole("combobox", { name: "Role to add" })).toHaveTextContent("Viewer")
  })

  it("starts every newly found person as Viewer, whatever was chosen before", async () => {
    let user = CAROL
    http.route(LOOKUP, () => ({ user: { ...user, email: null } }))
    renderPanel()
    await find("carol")
    const role = () => screen.findByRole("combobox", { name: "Role to add" })
    const chooseOwner = async () => {
      await userEvent.click(await role())
      await userEvent.click(await screen.findByRole("option", { name: "Owner" }))
      expect(await role()).toHaveTextContent("Owner")
    }

    await chooseOwner()
    await userEvent.clear(field())
    user = { ...CAROL, id: "u4", username: "dave" }
    await userEvent.type(field(), "dave{Enter}")
    await screen.findByText("dave")
    expect(await role()).toHaveTextContent("Viewer")

    // The same text can name someone else by the next Find.
    await chooseOwner()
    user = { ...CAROL, id: "u5", username: "erin" }
    await userEvent.click(screen.getByRole("button", { name: "Find" }))
    await screen.findByText("erin")
    expect(await role()).toHaveTextContent("Viewer")
  })

  it("shows the address only when the answer has it", async () => {
    http.route(LOOKUP, (request) => {
      const byAddress = new URL(request.url).searchParams.get("q")!.includes("@")
      return { user: { ...CAROL, email: byAddress ? "carol@example.org" : null } }
    })
    renderPanel()
    await find("carol")
    await screen.findByText("carol")
    expect(screen.queryByText("carol@example.org")).not.toBeInTheDocument()

    await userEvent.clear(field())
    await userEvent.type(field(), "carol@example.org{Enter}")
    expect(await screen.findByText("carol@example.org")).toBeInTheDocument()
  })

  it("says so inline when nobody is found, until the text is edited", async () => {
    http.route(LOOKUP, { user: null })
    renderPanel()
    await find("car")

    const sentence = await screen.findByText(NOBODY)
    expect(sentence).toHaveAttribute("role", "status")
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
    expect(toasts()).toEqual([])

    await userEvent.type(field(), "o")
    expect(screen.queryByText(NOBODY)).not.toBeInTheDocument()
  })

  it("drops the found person as soon as the text is edited", async () => {
    http.route(LOOKUP, FOUND_CAROL)
    renderPanel()
    await find("carol")
    await screen.findByRole("button", { name: "Add member" })

    await userEvent.type(field(), "x")
    expect(screen.queryByText("carol")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
  })

  it("offers no way to add someone who is already a member", async () => {
    http.route(LOOKUP, { user: { ...BOB, email: null } })
    renderPanel()
    await find("bob")

    expect(await screen.findByText("Already a member")).toBeInTheDocument()
    expect(screen.queryByRole("combobox", { name: "Role to add" })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
  })

  it("toasts an API error and posts nothing when the lookup fails", async () => {
    http.route(LOOKUP, { detail: "Boom" }, 500)
    renderPanel()
    await find("carol")

    await waitFor(() =>
      expect(toasts()).toContainEqual(expect.objectContaining({ kind: "error", message: "Boom" })),
    )
    expect(screen.queryByText(NOBODY)).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Add member" })).not.toBeInTheDocument()
    expect(posts()).toHaveLength(0)
  })
})
