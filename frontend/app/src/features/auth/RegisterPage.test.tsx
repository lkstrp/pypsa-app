/**
 * The register page posts {username, email, password} to /auth/register. The
 * auth store boots with mode "loading" and registrationEnabled false before
 * /version resolves, so the page must not read that boot state as "registration
 * is off" and bounce to /login before the real answer arrives.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { useAuth } from "@/lib/stores/auth"
import { VERSION, apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import RegisterPage from "./RegisterPage"

const VERSION_PATH = "/api/v1/version/"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

/** Reports the resolved auth mode, so a test can wait for the page to see the server's answer. */
function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

/** Mounts the page for an anonymous visitor (`/auth/me` answers 401) of a server with open registration. */
const setup = async () => {
  renderApp(
    <>
      <RegisterPage />
      <Mode />
    </>,
    {
      stub: http,
      route: "/register",
      auth: {
        me: null,
        version: {
          auth: { ...VERSION.auth, registration_enabled: true, registration_approval: true },
        },
      },
    },
  )
  await screen.findByText("mode:anonymous")
}

describe("RegisterPage", () => {
  it("renders nothing and does not redirect while the auth store is still loading", async () => {
    http.route(VERSION_PATH, () => new Promise(() => {}))
    http.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
    renderApp(
      <>
        <RegisterPage />
        <Mode />
      </>,
      { stub: http, route: "/register" },
    )
    await waitFor(() => expect(http.requests.some((r) => r.path === VERSION_PATH)).toBe(true))
    expect(screen.getByText("mode:loading")).toBeInTheDocument()
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("renders nothing and does not redirect when the session is unreachable", async () => {
    http.route(VERSION_PATH, { detail: "down" }, 500)
    http.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
    renderApp(
      <>
        <RegisterPage />
        <Mode />
      </>,
      { stub: http, route: "/register" },
    )
    await screen.findByText("mode:error")
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("posts the credentials to /auth/register", async () => {
    http.route("/api/v1/auth/register", () => ({ message: "ok" }))
    await setup()

    expect(screen.getByRole("heading", { name: "Create an account" })).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/register")
    expect(req).toBeDefined()
    expect(req?.method).toBe("POST")
    expect(req?.body).toEqual({
      username: "ada",
      email: "ada@example.org",
      password: "a few plain words",
    })
  })

  const registrations = () => apiRequests(http).filter((r) => r.path === "/api/v1/auth/register")

  const fill = async () => {
    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))
  }

  it("shows the server's detail inline on a 400", async () => {
    http.route("/api/v1/auth/register", { detail: "Username already registered" }, 400)
    await setup()
    await fill()
    expect(await screen.findByText("Username already registered")).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toBeInTheDocument()
  })

  it("shows the username rule before anything is typed", async () => {
    await setup()
    expect(screen.getByLabelText("Username")).toHaveAccessibleDescription(
      "1 to 64 letters (A to Z), digits, dots, dashes and underscores.",
    )
    expect(screen.getByLabelText("Username")).toHaveAttribute(
      "title",
      "1 to 64 letters (A to Z), digits, dots, dashes and underscores.",
    )
  })

  it("refuses a name with an umlaut in the browser and sends nothing", async () => {
    await setup()
    await userEvent.type(screen.getByLabelText("Username"), "jörg")
    await userEvent.type(screen.getByLabelText("Email"), "jorg@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    expect(screen.getByLabelText("Username")).toBeInvalid()
    expect(registrations()).toHaveLength(0)
  })

  it("sends a name with dots, dashes, underscores and outer spaces", async () => {
    http.route("/api/v1/auth/register", { outcome: "pending" }, 201)
    await setup()
    await userEvent.type(screen.getByLabelText("Username"), " ada.b-c_1 ")
    expect(screen.getByLabelText("Username")).toBeValid()
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    await screen.findByRole("heading", { name: "Account created" })
    expect(registrations()[0].body).toMatchObject({ username: " ada.b-c_1 " })
  })

  it("shows the server's refusal of a username on a 422", async () => {
    const msg = "String should match pattern '^[A-Za-z0-9._-]+$'"
    http.route(
      "/api/v1/auth/register",
      { detail: [{ type: "string_pattern_mismatch", loc: ["body", "username"], msg }] },
      422,
    )
    await setup()
    await fill()

    expect(await screen.findByText("That request was not accepted.")).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toBeInTheDocument()
  })

  it("swaps the form for the approval copy on 201", async () => {
    http.route("/api/v1/auth/register", { outcome: "pending" }, 201)
    await setup()
    await fill()
    expect(await screen.findByText(/awaiting approval by an administrator/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("sends the same entries again from the check-your-inbox page", async () => {
    http.route("/api/v1/auth/register", { outcome: "verify_email" }, 202)
    await setup()
    await fill()
    expect(await screen.findByRole("heading", { name: "Check your inbox" })).toBeInTheDocument()
    expect(screen.getByText(/expires in 24 hours\./)).toBeInTheDocument()

    await userEvent.click(screen.getByRole("button", { name: "Send again" }))

    expect(
      await screen.findByText(
        "We sent another link to ada@example.org. One address gets at most three mails in an hour.",
      ),
    ).toBeInTheDocument()
    expect(registrations()).toHaveLength(2)
    expect(registrations()[1].body).toEqual({
      username: "ada",
      email: "ada@example.org",
      password: "a few plain words",
    })
  })

  it("shows a refusal of sending again on the check-your-inbox page", async () => {
    http.route("/api/v1/auth/register", { outcome: "verify_email" }, 202)
    await setup()
    await fill()
    await screen.findByRole("heading", { name: "Check your inbox" })
    http.route("/api/v1/auth/register", { detail: "Username already registered" }, 409)

    await userEvent.click(screen.getByRole("button", { name: "Send again" }))

    expect(await screen.findByText("Username already registered")).toBeInTheDocument()
    expect(screen.getByRole("heading", { name: "Check your inbox" })).toBeInTheDocument()
    expect(screen.queryByText(/We sent another link/)).not.toBeInTheDocument()
  })

  it("trusts the server's outcome over a cached verify_email capability", async () => {
    http.route("/api/v1/auth/register", { outcome: "pending" }, 201)
    renderApp(<RegisterPage />, {
      stub: http,
      route: "/register",
      auth: {
        me: null,
        version: {
          auth: { ...VERSION.auth, registration_enabled: true, registration_verify_email: true },
        },
      },
    })
    await screen.findByText(/confirm your email/i)
    await fill()
    expect(await screen.findByText(/awaiting approval by an administrator/i)).toBeInTheDocument()
    expect(screen.queryByRole("heading", { name: "Check your inbox" })).not.toBeInTheDocument()
  })
})
