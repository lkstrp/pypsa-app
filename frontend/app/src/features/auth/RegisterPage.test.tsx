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

  it("renders the form once loaded, anonymous, with registration enabled", async () => {
    await setup()
    expect(screen.getByRole("heading", { name: "Create an account" })).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toBeInTheDocument()
  })

  it("posts the credentials to /auth/register", async () => {
    http.route("/api/v1/auth/register", () => ({ message: "ok" }))
    await setup()

    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "hunter22")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/register")
    expect(req).toBeDefined()
    expect(req?.method).toBe("POST")
    expect(req?.body).toEqual({ username: "ada", email: "ada@example.org", password: "hunter22" })
  })

  const fill = async () => {
    await userEvent.type(screen.getByLabelText("Username"), "ada")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "hunter22")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))
  }

  it("shows the server's detail inline on a 400", async () => {
    http.route("/api/v1/auth/register", { detail: "Username already registered" }, 400)
    await setup()
    await fill()
    expect(await screen.findByText("Username already registered")).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toBeInTheDocument()
  })

  it("names the username rule on the field when the username has a space", async () => {
    http.route(
      "/api/v1/auth/register",
      {
        detail: [
          {
            type: "value_error",
            loc: ["body", "username"],
            msg: "Value error, Username cannot contain whitespace, control characters or '@'",
          },
        ],
      },
      422,
    )
    await setup()
    await userEvent.type(screen.getByLabelText("Username"), "Jane Doe")
    await userEvent.type(screen.getByLabelText("Email"), "jane@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "hunter22")
    await userEvent.click(screen.getByRole("button", { name: "Create account" }))

    expect(await screen.findByText(/cannot contain (spaces|whitespace)/i)).toBeInTheDocument()
    expect(screen.getByLabelText("Username")).toHaveAttribute("aria-invalid", "true")
    expect(screen.queryByText("That request was not accepted.")).not.toBeInTheDocument()
  })

  it("swaps the form for the approval copy on 201", async () => {
    http.route("/api/v1/auth/register", { outcome: "pending" }, 201)
    await setup()
    await fill()
    expect(await screen.findByText(/awaiting approval by an administrator/i)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument()
    expect(screen.queryByLabelText("Username")).not.toBeInTheDocument()
  })

  it("says check your inbox on a verify_email outcome and offers a resend", async () => {
    http.route("/api/v1/auth/register", { outcome: "verify_email" }, 202)
    http.route("/api/v1/auth/verify/resend", { message: "A new link has been sent." }, 202)
    await setup()
    await fill()
    expect(await screen.findByRole("heading", { name: "Check your inbox" })).toBeInTheDocument()
    expect(screen.getByText(/expires in 24 hours/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole("button", { name: "Send a new link" }))
    expect(apiRequests(http).find((r) => r.path === "/api/v1/auth/verify/resend")?.body).toEqual({
      email: "ada@example.org",
    })
    expect(await screen.findByText("A new link has been sent.")).toBeInTheDocument()
    expect(screen.queryByText(/expires in 24 hours/)).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send a new link" })).not.toBeInTheDocument()
  })

  it("mentions email confirmation in the form description when verification is on", async () => {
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
    expect(await screen.findByText(/confirm your email/i)).toBeInTheDocument()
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
