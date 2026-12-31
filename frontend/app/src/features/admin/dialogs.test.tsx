/** The admin form dialogs: what each one posts, when it closes, and the password length hint. */
import { QueryClient } from "@tanstack/react-query"
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it, vi } from "vitest"
import { queryClientOptions } from "@/lib/api/query-client"
import { apiRequests, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { CreateUserDialog, ResetPasswordDialog, UserWalletDialog } from "./dialogs"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

const posted = () => apiRequests(http).find((r) => r.method === "POST")

describe("CreateUserDialog", () => {
  it("posts the entered user and closes on 201", async () => {
    http.route("/api/v1/admin/users", { id: "u9", username: "maggie" }, 201)
    const onOpenChange = vi.fn()
    renderApp(<CreateUserDialog request={{ kind: "create-user" }} onOpenChange={onOpenChange} />, {
      stub: http,
    })

    await userEvent.type(screen.getByLabelText("Username"), "maggie")
    await userEvent.type(screen.getByLabelText(/Email/), "maggie@example.org")
    await userEvent.type(screen.getByLabelText("Password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Admin" }))
    await userEvent.click(screen.getByRole("button", { name: "Create user" }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(posted()?.path).toBe("/api/v1/admin/users")
    expect(posted()?.body).toEqual({
      username: "maggie",
      email: "maggie@example.org",
      password: "a few plain words",
      role: "admin",
    })
  })
})

describe("ResetPasswordDialog", () => {
  const setup = () => {
    const onOpenChange = vi.fn()
    renderApp(
      <ResetPasswordDialog
        request={{ kind: "reset-password", id: "u1", label: "maggie" }}
        onOpenChange={onOpenChange}
      />,
      { stub: http },
    )
    return { onOpenChange }
  }

  it("posts the new password for the requested user and closes", async () => {
    http.route("/api/v1/admin/users/u1/reset-password", null, 204)
    const { onOpenChange } = setup()

    await userEvent.type(screen.getByLabelText("New password"), "a few plain words")
    await userEvent.click(screen.getByRole("button", { name: "Reset password" }))

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false))
    expect(posted()?.path).toBe("/api/v1/admin/users/u1/reset-password")
    expect(posted()?.body).toEqual({ password: "a few plain words" })
  })

  it("turns the length hint into an error below 15 characters", async () => {
    setup()
    expect(screen.getByText("At least 15 characters. A few words work well.")).not.toHaveAttribute(
      "role",
      "alert",
    )

    await userEvent.type(screen.getByLabelText("New password"), "x".repeat(14))

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "At least 15 characters. A few words work well.",
    )
    expect(screen.getByRole("button", { name: "Reset password" })).toBeDisabled()
  })
})

describe("UserWalletDialog", () => {
  const wallet = {
    user_id: "u1",
    holder_kind: "user",
    balance: 2_500_000,
    monthly_credit: 5_000_000,
    hard_limit: true,
    currency: "EUR",
  }
  const url = "/api/v1/admin/users/u1/wallet"
  const setup = (client?: QueryClient) =>
    renderApp(
      <UserWalletDialog
        request={{ kind: "user-wallet", id: "u1", label: "maggie" }}
        onOpenChange={vi.fn()}
      />,
      { stub: http, client },
    )
  const sent = (method: string, path: string) =>
    apiRequests(http).find((r) => r.method === method && r.path === path)

  it("shows the balance and the credit in currency", async () => {
    http.route(url, wallet)
    setup()

    expect(await screen.findByTestId("wallet-balance")).toHaveTextContent("2.50 EUR")
    expect(screen.getAllByLabelText(/Amount/)[0]).toHaveValue("5")
  })

  it("saves a currency amount as micro-units and an empty one as none", async () => {
    http.route(url, wallet)
    setup()
    const input = await screen.findAllByLabelText(/Amount/).then((l) => l[0])

    await userEvent.clear(input)
    await userEvent.type(input, "7.5")
    await userEvent.click(screen.getByRole("button", { name: "Save limits" }))
    await waitFor(() =>
      expect(sent("PATCH", url)?.body).toEqual({
        monthly_credit: 7_500_000,
        hard_limit: true,
      }),
    )

    await userEvent.clear(input)
    await userEvent.click(screen.getByRole("button", { name: "Save limits" }))
    await waitFor(() =>
      expect(
        apiRequests(http)
          .filter((r) => r.method === "PATCH")
          .at(-1)?.body,
      ).toEqual({
        monthly_credit: null,
        hard_limit: true,
      }),
    )
  })

  it("disables save until the credit or hard limit differs", async () => {
    http.route(url, wallet)
    setup()
    const save = await screen.findByRole("button", { name: "Save limits" })
    expect(save).toBeDisabled()

    await userEvent.click(screen.getByRole("switch", { name: "Hard limit" }))
    expect(save).toBeEnabled()
    await userEvent.click(screen.getByRole("switch", { name: "Hard limit" }))
    expect(save).toBeDisabled()
  })

  it("saves the hard limit with the credit only on save", async () => {
    http.route(url, wallet)
    setup()

    await userEvent.click(await screen.findByRole("switch", { name: "Hard limit" }))
    expect(sent("PATCH", url)).toBeUndefined()
    await userEvent.click(screen.getByRole("button", { name: "Save limits" }))

    await waitFor(() =>
      expect(sent("PATCH", url)?.body).toEqual({
        monthly_credit: 5_000_000,
        hard_limit: false,
      }),
    )
  })

  it("grants the amount in micro-units with the note", async () => {
    http.route(url, wallet)
    http.route(`${url}/grants`, { ...wallet, balance: 5_500_000 })
    setup()

    await userEvent.type(await screen.findAllByLabelText(/Amount/).then((l) => l[1]), "3")
    await userEvent.type(screen.getByLabelText(/^Note/), "welcome")
    await userEvent.click(screen.getByRole("button", { name: "Grant credit" }))

    await waitFor(() =>
      expect(sent("POST", `${url}/grants`)?.body).toEqual({
        amount: 3_000_000,
        note: "welcome",
      }),
    )
    expect(await screen.findByTestId("wallet-balance")).toHaveTextContent("5.50 EUR")
    await waitFor(() => expect(screen.getAllByLabelText(/Amount/)[1]).toHaveValue(""))
    expect(screen.getByLabelText(/^Note/)).toHaveValue("")
    expect(screen.getByRole("button", { name: "Grant credit" })).toBeDisabled()
  })

  it("keeps the grant disabled for a hex amount", async () => {
    http.route(url, wallet)
    setup()

    await userEvent.type(await screen.findAllByLabelText(/Amount/).then((l) => l[1]), "0x10")
    const grant = screen.getByRole("button", { name: "Grant credit" })
    expect(grant).toBeDisabled()
    await userEvent.click(grant)
    expect(sent("POST", `${url}/grants`)).toBeUndefined()
  })

  it("keeps save disabled for an exponent credit", async () => {
    http.route(url, wallet)
    setup()
    const input = await screen.findAllByLabelText(/Amount/).then((l) => l[0])

    await userEvent.clear(input)
    await userEvent.type(input, "1e3")
    await userEvent.click(screen.getByRole("switch", { name: "Hard limit" }))
    expect(screen.getByRole("button", { name: "Save limits" })).toBeDisabled()
  })

  it("grants the smallest amount as one micro-unit", async () => {
    http.route(url, wallet)
    http.route(`${url}/grants`, wallet)
    setup()

    await userEvent.type(await screen.findAllByLabelText(/Amount/).then((l) => l[1]), "0.000001")
    await userEvent.click(screen.getByRole("button", { name: "Grant credit" }))

    await waitFor(() =>
      expect(sent("POST", `${url}/grants`)?.body).toEqual({ amount: 1, note: null }),
    )
  })

  const creditField = () => screen.getAllByLabelText(/Amount/)[0]
  const grantField = () => screen.getAllByLabelText(/Amount/)[1]
  const saveButton = () => screen.getByRole("button", { name: "Save limits" })
  const balanceShows = (text: string) =>
    waitFor(() => expect(screen.getByTestId("wallet-balance")).toHaveTextContent(text))

  /** Opens on credit 20, closes, and reopens on that cache once the server's credit is 50. */
  const reopenAfterCreditChange = async () => {
    // The default test client drops its cache on unmount, so the reopen would not see stale data.
    const client = new QueryClient(queryClientOptions)
    http.route(url, { ...wallet, monthly_credit: 20_000_000 })
    const { unmount } = setup(client)
    await balanceShows("2.50 EUR")
    unmount()

    http.route(url, { ...wallet, balance: 9_000_000, monthly_credit: 50_000_000 })
    setup(client)
    expect(creditField()).toHaveValue("20")
    await balanceShows("9.00 EUR")
  }

  it("shows the server's credit after a reopen on cached data", async () => {
    await reopenAfterCreditChange()

    expect(creditField()).toHaveValue("50")
    expect(saveButton()).toBeDisabled()
  })

  it("sends nothing on Enter in the untouched credit field after a reopen", async () => {
    await reopenAfterCreditChange()
    expect(creditField()).toHaveFocus()

    await userEvent.keyboard("{Enter}")

    expect(sent("PATCH", url)).toBeUndefined()
  })

  it("saves a flipped hard limit with the server's credit after a reopen", async () => {
    await reopenAfterCreditChange()

    await userEvent.click(screen.getByRole("switch", { name: "Hard limit" }))
    await userEvent.click(saveButton())

    await waitFor(() =>
      expect(sent("PATCH", url)?.body).toEqual({
        monthly_credit: 50_000_000,
        hard_limit: false,
      }),
    )
  })

  it("keeps typed text through a refetch and saves it", async () => {
    http.route(url, wallet)
    const { client } = setup(new QueryClient(queryClientOptions))
    await balanceShows("2.50 EUR")
    await userEvent.clear(creditField())
    await userEvent.type(creditField(), "7.5")
    await userEvent.type(grantField(), "3")
    await userEvent.type(screen.getByLabelText(/^Note/), "welcome")

    http.route(url, { ...wallet, balance: 9_000_000, monthly_credit: 50_000_000 })
    void client.invalidateQueries()
    await balanceShows("9.00 EUR")

    expect(creditField()).toHaveValue("7.5")
    expect(grantField()).toHaveValue("3")
    expect(screen.getByLabelText(/^Note/)).toHaveValue("welcome")
    await userEvent.click(saveButton())
    await waitFor(() =>
      expect(sent("PATCH", url)?.body).toEqual({
        monthly_credit: 7_500_000,
        hard_limit: true,
      }),
    )
  })

  it("shows the server's credit after a save", async () => {
    http.route(url, wallet)
    setup()
    await balanceShows("2.50 EUR")
    await userEvent.clear(creditField())
    await userEvent.type(creditField(), "20.0")

    http.route(url, { ...wallet, monthly_credit: 20_000_000 })
    await userEvent.click(saveButton())

    await waitFor(() => expect(creditField()).toHaveValue("20"))
    expect(saveButton()).toBeDisabled()
  })

  it("keeps the typed credit after a failed save", async () => {
    http.route(url, wallet)
    setup()
    await balanceShows("2.50 EUR")
    await userEvent.clear(creditField())
    await userEvent.type(creditField(), "7.5")

    http.reply({ detail: "The wallet could not be saved." }, 500)
    await userEvent.click(saveButton())

    await waitFor(() => expect(sent("PATCH", url)).toBeDefined())
    await waitFor(() => expect(saveButton()).toBeEnabled())
    expect(creditField()).toHaveValue("7.5")
  })
})
