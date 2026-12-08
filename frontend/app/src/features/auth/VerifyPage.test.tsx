/** The token is posted only on button press, so a mail scanner opening the link cannot spend it. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { VERSION, apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import VerifyPage from "./VerifyPage"

const VERIFY = "/api/v1/auth/verify"
const RESEND = "/api/v1/auth/verify/resend"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const setup = (route = "/verify?token=abc") =>
  renderApp(<VerifyPage />, {
    stub: http,
    route,
    auth: { me: null, version: { auth: { ...VERSION.auth, registration_enabled: true } } },
  })

describe("VerifyPage", () => {
  it("does not post on load", async () => {
    http.route(VERIFY, { status: "active" })
    setup()
    await screen.findByRole("button", { name: "Confirm email" })
    expect(apiRequests(http).some((r) => r.path === VERIFY)).toBe(false)
  })

  it("posts the token and offers sign in when active", async () => {
    http.route(VERIFY, { status: "active" })
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Confirm email" }))
    expect(await screen.findByText("Email confirmed")).toBeInTheDocument()
    expect(apiRequests(http).find((r) => r.path === VERIFY)?.body).toEqual({ token: "abc" })
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument()
  })

  it("says the account awaits approval when pending", async () => {
    http.route(VERIFY, { status: "pending" })
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Confirm email" }))
    expect(
      await screen.findByText(/Your account now awaits administrator approval/),
    ).toBeInTheDocument()
  })

  it("shows the resend form on an invalid token and requests a new link", async () => {
    http.route(
      VERIFY,
      {
        detail: "This verification link is invalid or has expired.",
        code: "verification_token_invalid",
      },
      422,
    )
    http.route(
      RESEND,
      { message: "If a sign-up is waiting for this address, a new link has been sent." },
      202,
    )
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Confirm email" }))
    expect(await screen.findByText("Link invalid or expired")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login")
    await userEvent.type(screen.getByLabelText("Email"), "ada@example.org")
    await userEvent.click(screen.getByRole("button", { name: "Send a new link" }))
    expect(
      await screen.findByText(
        "If a sign-up is waiting for this address, a new link has been sent.",
      ),
    ).toBeInTheDocument()
    expect(screen.getByRole("heading", { name: "Check your inbox" })).toBeInTheDocument()
    expect(screen.queryByText(/Enter your email address/)).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send a new link" })).not.toBeInTheDocument()
    expect(apiRequests(http).find((r) => r.path === RESEND)?.body).toEqual({
      email: "ada@example.org",
    })
  })

  it("shows the resend form when there is no token", async () => {
    setup("/verify")
    expect(await screen.findByText("Get a new link")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Confirm email" })).not.toBeInTheDocument()
  })

  it("shows the server message and a register link on a conflict", async () => {
    http.route(VERIFY, { detail: "That username was taken.", code: "signup_conflict" }, 409)
    setup()
    await userEvent.click(await screen.findByRole("button", { name: "Confirm email" }))
    expect(await screen.findByText("That username was taken.")).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Create account" })).toHaveAttribute(
      "href",
      "/register",
    )
  })
})
