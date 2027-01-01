/** The page asks for a link and says the same whatever the address, since the server tells nobody who has an account. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import {
  ME,
  VERSION,
  apiRequests,
  renderApp,
  stubFetch,
  type FetchStub,
} from "@/test/query-harness"
import { useLocation } from "react-router"
import ForgotPasswordPage from "./ForgotPasswordPage"

const FORGOT = "/api/v1/auth/forgot-password"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

afterEach(() => vi.unstubAllGlobals())

function Path() {
  return <p>path:{useLocation().pathname}</p>
}

const setup = ({
  mail = true,
  enabled = true,
  setupRequired = false,
  me = null as typeof ME | null,
} = {}) =>
  renderApp(
    <>
      <ForgotPasswordPage />
      <Path />
    </>,
    {
      stub: http,
      route: "/forgot-password",
      auth: {
        me,
        version: {
          auth: {
            ...VERSION.auth,
            enabled,
            password_reset_by_mail: mail,
            setup_required: setupRequired,
          },
        },
      },
    },
  )

const ask = async (email: string) => {
  await userEvent.type(await screen.findByLabelText("Email"), email)
  await userEvent.click(screen.getByRole("button", { name: "Send link" }))
}

describe("ForgotPasswordPage", () => {
  it("posts the address and promises a mail only if an account exists", async () => {
    http.route(FORGOT, () => new Response(null, { status: 204 }))
    setup()
    await ask("ada@example.com")

    expect(await screen.findByRole("heading", { name: "Check your inbox" })).toBeInTheDocument()
    expect(
      screen.getByText(
        "If an active account with the confirmed address ada@example.com exists, a link is on its way. It is valid for one hour.",
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByText(
        "One address gets at most three mails in an hour. If none arrives, an administrator can help.",
      ),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText("Email")).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login")
    expect(apiRequests(http).find((r) => r.path === FORGOT)?.body).toEqual({
      email: "ada@example.com",
    })
  })

  it("keeps the form and shows the error when the request fails", async () => {
    http.route(FORGOT, { detail: "Too many requests" }, 429)
    setup()
    await ask("ada@example.com")

    expect(await screen.findByText("Too many requests")).toBeInTheDocument()
    expect(screen.getByLabelText("Email")).toHaveValue("ada@example.com")
  })

  it("points to the administrator and has no form without a mail server", async () => {
    setup({ mail: false })

    expect(
      await screen.findByText("Ask your administrator for a new password."),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText("Email")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Send link" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login")
  })

  it("leaves for the setup or the app when there is nothing to reset here", async () => {
    const first = setup({ setupRequired: true })
    await waitFor(() => expect(screen.getByText("path:/setup")).toBeInTheDocument())
    first.unmount()

    setup({ enabled: false })
    await waitFor(() => expect(screen.getByText("path:/")).toBeInTheDocument())
  })

  it("offers the form in a browser that is still signed in", async () => {
    setup({ me: ME })
    expect(await screen.findByLabelText("Email")).toBeInTheDocument()
  })
})
