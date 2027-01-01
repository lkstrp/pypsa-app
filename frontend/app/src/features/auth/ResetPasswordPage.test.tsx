/** The token comes from the fragment and is posted only on submit, so a mail program opening the link cannot spend it. */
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
import { Link } from "react-router"
import ResetPasswordPage from "./ResetPasswordPage"

const RESET = "/api/v1/auth/reset-password"
const PASSWORD = "a few plain words"

let http: FetchStub
let assign: ReturnType<typeof vi.fn>

beforeEach(() => {
  http = stubFetch()
  assign = vi.fn()
  vi.stubGlobal("location", { ...window.location, assign })
})

afterEach(() => vi.unstubAllGlobals())

const setup = ({
  route = "/reset-password#token=abc",
  mail = true,
  me = null as typeof ME | null,
} = {}) =>
  renderApp(
    <>
      <ResetPasswordPage />
      <Link to="#token=newer">Newer link</Link>
    </>,
    {
      stub: http,
      route,
      auth: { me, version: { auth: { ...VERSION.auth, password_reset_by_mail: mail } } },
    },
  )

const choose = async (password = PASSWORD) => {
  await userEvent.type(await screen.findByLabelText("New password"), password)
  await userEvent.click(screen.getByRole("button", { name: "Change password" }))
}

const posted = () => apiRequests(http).filter((r) => r.path === RESET)

describe("ResetPasswordPage", () => {
  it("sends nothing until the form is submitted", async () => {
    setup()
    expect(await screen.findByLabelText("New password")).toHaveAttribute(
      "autocomplete",
      "new-password",
    )
    expect(posted()).toEqual([])
  })

  it.each([
    ["signed out", null],
    ["still signed in", ME],
  ])("changes the password in a browser that is %s", async (_, me) => {
    http.route(RESET, () => new Response(null, { status: 204 }))
    setup({ me })
    await choose()

    expect(
      await screen.findByRole("heading", { name: "Your password is changed" }),
    ).toBeInTheDocument()
    expect(posted().map((r) => r.body)).toEqual([{ token: "abc", password: PASSWORD }])
    expect(assign).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }))
    expect(assign).toHaveBeenCalledWith("/login")
  })

  it("does not submit a password under 15 characters", async () => {
    setup()
    await choose("fourteen chars")
    expect(screen.getByRole("button", { name: "Change password" })).toBeDisabled()
    await userEvent.type(screen.getByLabelText("New password"), "{Enter}")
    expect(posted()).toEqual([])
  })

  it("calls a refused link not valid and offers a new one", async () => {
    http.route(
      RESET,
      { detail: "This link is not valid any more.", code: "password_reset_token_invalid" },
      422,
    )
    setup()
    await choose()

    expect(
      await screen.findByRole("heading", { name: "This link is not valid any more" }),
    ).toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Send a new link" })).toHaveAttribute(
      "href",
      "/forgot-password",
    )
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login")
  })

  it("starts over when another link is opened in the same tab", async () => {
    http.route(RESET, { detail: "Refused", code: "password_reset_token_invalid" }, 422)
    setup()
    await choose()
    await screen.findByRole("heading", { name: "This link is not valid any more" })

    await userEvent.click(screen.getByRole("link", { name: "Newer link" }))
    expect(await screen.findByLabelText("New password")).toHaveValue("")
    await choose()
    await waitFor(() =>
      expect(posted().at(-1)?.body).toEqual({ token: "newer", password: PASSWORD }),
    )
  })

  it("treats a link without a token as not valid, and offers no new one without a mail server", async () => {
    setup({ route: "/reset-password", mail: false })
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: "This link is not valid any more" }),
      ).toBeInTheDocument(),
    )
    expect(screen.queryByRole("link", { name: "Send a new link" })).not.toBeInTheDocument()
    expect(screen.getByRole("link", { name: "Sign in" })).toBeInTheDocument()
  })

  it("keeps the form on any other error", async () => {
    http.route(RESET, { detail: "Too many requests" }, 429)
    setup()
    await choose()

    expect(await screen.findByText("Too many requests")).toBeInTheDocument()
    expect(screen.getByLabelText("New password")).toHaveValue(PASSWORD)
  })
})
