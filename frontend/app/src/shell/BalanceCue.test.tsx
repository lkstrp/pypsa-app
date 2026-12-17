/** The rail's balance cue: gating, tone and failed-read behaviour. */
import { screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { afterEach, beforeEach, describe, expect, it } from "vitest"
import { useDialogStore } from "@/lib/stores/dialogs"
import { ME, VERSION, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { BalanceCue } from "./BalanceCue"

let http: FetchStub

const WALLET: {
  currency: string
  gating: boolean
  balance: number
  monthly_credit: number | null
} = {
  currency: "EUR",
  gating: true,
  balance: 50_000_000,
  monthly_credit: 100_000_000,
}

function routeWallet(wallet: Partial<typeof WALLET> | null, billing = true) {
  http.route("/api/v1/version/", { ...VERSION, billing })
  http.route("/api/v1/auth/me", ME)
  if (wallet) http.route("/api/v1/me/wallet", { ...WALLET, ...wallet })
  else http.route("/api/v1/me/wallet", { detail: "boom" }, 500)
}

function renderCue() {
  return renderApp(
    <>
      <p>page</p>
      <BalanceCue />
    </>,
    { stub: http },
  )
}

beforeEach(() => {
  http = stubFetch()
  localStorage.removeItem("pypsa-version-cache")
  useDialogStore.setState({ open: null })
})

afterEach(() => localStorage.removeItem("pypsa-version-cache"))

describe("BalanceCue", () => {
  it("is muted above 10% of the monthly credit", async () => {
    routeWallet({})
    renderCue()
    const button = await screen.findByRole("button", { name: /Balance · 50\.00 EUR/ })
    expect(button.querySelector("svg")).toHaveClass("text-muted-foreground")
  })

  it("warns below 10% of the monthly credit", async () => {
    routeWallet({ balance: 5_000_000 })
    renderCue()
    const button = await screen.findByRole("button", { name: /Balance · 5\.00 EUR/ })
    expect(button.querySelector("svg")).toHaveClass("text-warning")
  })

  it("reads Out of credit in destructive at zero", async () => {
    routeWallet({ balance: 0 })
    renderCue()
    const button = await screen.findByRole("button", { name: /Out of credit/ })
    expect(button.querySelector("svg")).toHaveClass("text-destructive")
  })

  it("stays muted at a low positive balance without a monthly credit", async () => {
    routeWallet({ balance: 1_000_000, monthly_credit: null })
    renderCue()
    const button = await screen.findByRole("button", { name: /Balance · 1\.00 EUR/ })
    expect(button.querySelector("svg")).toHaveClass("text-muted-foreground")
  })

  it("is absent when billing is off", async () => {
    routeWallet({}, false)
    renderCue()
    await screen.findByText("page")
    expect(screen.queryByRole("button", { name: /Balance/ })).toBeNull()
    expect(http.requests.some((r) => r.url.includes("/me/wallet"))).toBe(false)
  })

  it("is absent when the wallet read fails", async () => {
    routeWallet(null)
    renderCue()
    await screen.findByText("page")
    await new Promise((r) => setTimeout(r, 100))
    expect(screen.queryByRole("button", { name: /Balance|Out of credit/ })).toBeNull()
  })

  it("opens Settings on Usage when clicked", async () => {
    routeWallet({})
    renderCue()
    await userEvent.click(await screen.findByRole("button", { name: /Balance/ }))
    expect(useDialogStore.getState().open).toEqual({ kind: "settings", section: "usage" })
  })
})
