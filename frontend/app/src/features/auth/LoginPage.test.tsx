/**
 * The login page posts {identifier, password} to /auth/login. A pending account
 * comes back 403 with code `account_pending` and must be told inline, not bounced. The register
 * link only exists where the server allows self-service sign-up. The payload
 * shapes here mirror backend/api/routes/auth.py.
 */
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
import LoginPage from "./LoginPage"

type AuthSettings = {
  registration_enabled?: boolean
  password_reset_by_mail?: boolean
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.unstubAllGlobals())

/** Reports the resolved auth mode, so a test can wait for the page to see the server's answer. */
function Mode() {
  return <p>mode:{useAuth().mode}</p>
}

/** Anonymous (`/auth/me` answers 401) with the server's auth settings; resolves once the provider has settled. */
const setup = async (settings: AuthSettings = {}, route = "/login") => {
  renderApp(
    <>
      <LoginPage />
      <Mode />
    </>,
    {
      stub: http,
      route,
      auth: { me: null, version: { auth: { ...VERSION.auth, ...settings } } },
    },
  )
  await screen.findByText("mode:anonymous")
}

describe("LoginPage", () => {
  it("posts the credentials to /auth/login", async () => {
    http.route("/api/v1/auth/login", ME)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() => {
      const req = apiRequests(http).find((r) => r.path === "/api/v1/auth/login")
      expect(req).toBeDefined()
      expect(req?.method).toBe("POST")
      expect(req?.body).toEqual({ identifier: "ada", password: "hunter2" })
    })
  })

  it("tells an unapproved account it is awaiting approval, without leaving the form", async () => {
    http.route(
      "/api/v1/auth/login",
      { detail: "Your account is pending approval", code: "account_pending" },
      403,
    )
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText(/awaiting approval/i)).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toBeInTheDocument()
  })

  it("keeps the sign-in button disabled after success, since the page hard-navigates", async () => {
    vi.stubGlobal("location", { ...window.location, assign: vi.fn() })
    http.route("/api/v1/auth/login", ME)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))
    await waitFor(() => expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled())
  })

  it("does not claim awaiting approval for a 403 without the account_pending code", async () => {
    http.route("/api/v1/auth/login", { detail: "pending" }, 403)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText("pending")).toBeInTheDocument()
    expect(screen.queryByText(/awaiting approval/i)).not.toBeInTheDocument()
  })

  it("shows a generic message on bad credentials", async () => {
    http.route("/api/v1/auth/login", { detail: "Invalid credentials" }, 401)
    await setup()
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "nope")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    expect(await screen.findByText("Incorrect username or password.")).toBeInTheDocument()
  })

  it("a successful login lands on the `next` path", async () => {
    const assign = vi.fn()
    vi.stubGlobal("location", { ...window.location, assign })
    http.route("/api/v1/auth/login", ME)
    await setup({}, "/login?next=%2Fprojects%2F1")
    await userEvent.type(screen.getByLabelText("Username or email"), "ada")
    await userEvent.type(screen.getByLabelText("Password"), "hunter2")
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))

    await waitFor(() => expect(assign).toHaveBeenCalledWith("/projects/1"))
  })

  it("offers the register link when registration is enabled", async () => {
    await setup({ registration_enabled: true })
    expect(screen.getByRole("link", { name: /sign up/i })).toBeInTheDocument()
  })

  it("says nothing about an account when sign-up is off", async () => {
    await setup({ registration_enabled: false })
    expect(screen.queryByText(/have an account/)).not.toBeInTheDocument()
    expect(screen.queryByRole("link", { name: /sign up/i })).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Sign up" })).not.toBeInTheDocument()
  })

  it("links to the reset page when the server can send mail", async () => {
    await setup({ password_reset_by_mail: true })
    expect(screen.getByRole("link", { name: "Forgot your password?" })).toHaveAttribute(
      "href",
      "/forgot-password",
    )
    expect(screen.queryByText(/Ask your administrator/)).not.toBeInTheDocument()
  })

  it("points to the administrator when the server cannot send mail", async () => {
    await setup({ password_reset_by_mail: false })
    expect(screen.getByText("Ask your administrator for a new password.")).toBeInTheDocument()
    expect(screen.queryByText("Forgot your password?")).not.toBeInTheDocument()
  })

  it("shows neither way to a new password before the server answers", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}))
    http.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
    renderApp(<LoginPage />, { stub: http, route: "/login" })
    expect(await screen.findByLabelText("Password")).toBeInTheDocument()
    expect(screen.queryByText("Forgot your password?")).not.toBeInTheDocument()
    expect(screen.queryByText(/Ask your administrator/)).not.toBeInTheDocument()
  })

  it("`/login?error=oidc_failed` shows no error", async () => {
    await setup({}, "/login?error=oidc_failed")
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
  })
})
