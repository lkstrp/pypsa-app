/** The token is posted only on submit, with the sign-up password, so a mail scanner opening the link cannot spend it. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { Route, Routes } from "react-router"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { VERSION, apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import VerifyPage from "./VerifyPage"

const VERIFY = "/api/v1/auth/verify"

let http: FetchStub
let assign: ReturnType<typeof vi.fn>

beforeEach(() => {
  http = stubFetch()
  assign = vi.fn()
  vi.stubGlobal("location", { ...window.location, assign })
})

afterEach(() => vi.unstubAllGlobals())

const setup = ({ route = "/verify?token=abc", enabled = true, approval = false } = {}) =>
  renderApp(<VerifyPage />, {
    stub: http,
    route,
    auth: {
      me: null,
      version: {
        auth: { ...VERSION.auth, registration_enabled: enabled, registration_approval: approval },
      },
    },
  })

const finish = async (password = "a few plain words") => {
  await userEvent.type(await screen.findByLabelText("Password"), password)
  await userEvent.click(screen.getByRole("button", { name: "Finish sign-up" }))
}

const deadLink = {
  detail: "This verification link is invalid or has expired.",
  code: "verification_token_invalid",
}

describe("VerifyPage", () => {
  it("leads to the setup while the server is not set up", async () => {
    renderApp(
      <Routes>
        <Route path="/verify" element={<VerifyPage />} />
        <Route path="/setup" element={<p>setup page</p>} />
      </Routes>,
      {
        stub: http,
        route: "/verify?token=abc",
        auth: { me: null, version: { auth: { ...VERSION.auth, setup_required: true } } },
      },
    )
    expect(await screen.findByText("setup page")).toBeInTheDocument()
  })

  it("renders nothing while the auth mode is loading", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}))
    http.route("/api/v1/auth/me", { detail: "Not authenticated" }, 401)
    renderApp(<VerifyPage />, { stub: http, route: "/verify?token=abc" })
    await waitFor(() => expect(http.requests.length).toBeGreaterThan(0))
    expect(screen.queryByRole("heading")).not.toBeInTheDocument()
  })

  it("does not post on load", async () => {
    setup()
    await screen.findByRole("button", { name: "Finish sign-up" })
    expect(apiRequests(http).some((r) => r.path === VERIFY)).toBe(false)
  })

  it("says that finishing signs in when no approval is needed", async () => {
    setup()
    expect(
      await screen.findByText(
        "Enter the password you chose. It finishes your sign-up and signs you in.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole("heading", { name: "Finish your sign-up" })).toBeInTheDocument()
    expect(document.title).toContain("Finish your sign-up")
  })

  it("names the approval when accounts need one", async () => {
    setup({ approval: true })
    expect(
      await screen.findByText(
        "Enter the password you chose. It finishes your sign-up. An admin approves your account next.",
      ),
    ).toBeInTheDocument()
  })

  it("posts the token with the password and opens the app when active", async () => {
    http.route(VERIFY, { status: "active" })
    setup()
    await finish()
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"))
    expect(apiRequests(http).find((r) => r.path === VERIFY)?.body).toEqual({
      token: "abc",
      password: "a few plain words",
    })
    expect(screen.getByRole("button", { name: "Finish sign-up" })).toBeDisabled()
  })

  it("says the account is waiting when pending and does not navigate", async () => {
    http.route(VERIFY, { status: "pending" })
    setup({ approval: true })
    await finish()
    expect(
      await screen.findByRole("heading", { name: "Your account is waiting" }),
    ).toBeInTheDocument()
    expect(
      screen.getByText("An admin has to approve it before you can sign in."),
    ).toBeInTheDocument()
    expect(assign).not.toHaveBeenCalled()
  })

  it("keeps the form on a wrong password and offers to sign up again", async () => {
    http.route(
      VERIFY,
      {
        detail: "This password does not match your sign-up. Check it, or sign up again.",
        code: "signup_password_mismatch",
      },
      422,
    )
    setup()
    await finish("wrong-password")
    expect(
      await screen.findByText(
        "This password does not match your sign-up. Check it, or sign up again.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByLabelText("Password")).toHaveAttribute("aria-invalid", "true")
    expect(screen.getByRole("button", { name: "Finish sign-up" })).toBeInTheDocument()
    expect(screen.getByText(/Forgot your password\?/)).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign up again" })).toHaveAttribute("href", "/register")
  })

  it("calls a refused link not valid and offers sign up and sign in", async () => {
    http.route(VERIFY, deadLink, 422)
    setup()
    await finish()
    expect(
      await screen.findByRole("heading", { name: "This link is not valid any more" }),
    ).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign up" })).toHaveAttribute("href", "/register")
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login")
  })

  it("offers only sign in on a dead link when sign-up is off", async () => {
    setup({ route: "/verify", enabled: false })
    expect(
      await screen.findByRole("heading", { name: "This link is not valid any more" }),
    ).toBeInTheDocument()
    expect(screen.queryByRole("link", { name: "Sign up" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument()
  })

  it("shows the server message and a register link on a conflict", async () => {
    http.route(VERIFY, { detail: "That username was taken.", code: "signup_conflict" }, 409)
    setup()
    await finish()
    expect(await screen.findByText("That username was taken.")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Create account" })).toHaveAttribute(
      "href",
      "/register",
    )
  })
})
