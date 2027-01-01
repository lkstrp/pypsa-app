/** The setup page posts the first admin, then hard-navigates home. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { useAuth } from "@/lib/stores/auth"
import {
  ME,
  VERSION,
  apiRequests,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import SetupPage from "./SetupPage"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.unstubAllGlobals())

function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

const setup = async () => {
  renderApp(
    <>
      <SetupPage />
      <Mode />
    </>,
    {
      stub: http,
      route: "/setup",
      auth: { me: null, version: { auth: { ...VERSION.auth, setup_required: true } } },
    },
  )
  await screen.findByText("mode:anonymous")
}

describe("SetupPage", () => {
  it("posts the first admin and redirects home", async () => {
    const assign = vi.fn()
    vi.stubGlobal("location", { ...window.location, assign })
    http.route("/api/v1/auth/setup", ME)
    await setup()

    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create admin account" }))

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"))
    const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/setup")
    expect(req?.method).toBe("POST")
    expect(req?.body).toEqual({
      username: "ada",
      email: "ada@example.org",
      password: "a few plain words",
    })
    expect(screen.getByRole("button", { name: "Create admin account" })).toBeDisabled()
  })

  it("shows the username rule before anything is typed", async () => {
    await setup()
    expect(screen.getByLabelText("Username")).toHaveAccessibleDescription(
      "1 to 64 letters (A to Z), digits, dots, dashes and underscores.",
    )
  })

  it("refuses a name with an umlaut in the browser and sends nothing", async () => {
    await setup()
    await userEvent.type(screen.getByLabelText("Username"), "jörg")
    await userEvent.type(screen.getByLabelText("Email"), "jorg@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create admin account" }))

    expect(screen.getByLabelText("Username")).toBeInvalid()
    expect(apiRequests(http).filter((r) => r.path === "/api/v1/auth/setup")).toHaveLength(0)
  })

  it("sends a name with dots, dashes, underscores and outer spaces", async () => {
    vi.stubGlobal("location", { ...window.location, assign: vi.fn() })
    http.route("/api/v1/auth/setup", ME)
    await setup()
    await userEvent.type(screen.getByLabelText("Username"), " ada.b-c_1 ")
    expect(screen.getByLabelText("Username")).toBeValid()
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create admin account" }))

    await waitFor(() =>
      expect(apiRequests(http).find((r) => r.path === "/api/v1/auth/setup")?.body).toMatchObject({
        username: " ada.b-c_1 ",
      }),
    )
  })
})
