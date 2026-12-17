import { render, screen } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import { refetchAll, stubFetch, testQueryClient, wrapper, type FetchStub } from "@/test/query-harness"
import { SettingsPanel } from "./SettingsPanel"

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

describe("SettingsPanel", () => {
  it("shows the error state when the first load fails", async () => {
    http.route("/api/settings", { detail: "settings down" }, 500)
    const Wrapper = wrapper(testQueryClient())
    render(<Wrapper><SettingsPanel /></Wrapper>)
    expect(await screen.findByRole("alert")).toHaveTextContent("settings down")
  })

  it("keeps the form and its unsaved edits when a refetch fails", async () => {
    const user = userEvent.setup()
    http.route("/api/settings", { k: 7 })
    const client = testQueryClient()
    const Wrapper = wrapper(client)
    render(<Wrapper><SettingsPanel /></Wrapper>)
    const k = await screen.findByLabelText(/^k /)
    await user.clear(k)
    await user.type(k, "9")
    http.route("/api/settings", { detail: "settings down" }, 500)
    await refetchAll(client)
    expect(screen.queryByRole("alert")).not.toBeInTheDocument()
    expect(screen.getByLabelText(/^k /)).toHaveValue(9)
  })
})
