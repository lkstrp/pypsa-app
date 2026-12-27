/** `AdjustPrompt` lists a chart's places, takes the choice between them and sends the message. */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it, vi } from "vitest"
import type { DocumentUse } from "@/lib/api/types"
import { renderApp, stubFetch } from "@/test/query-harness"
import { AdjustPrompt } from "./AdjustPrompt"

const USES_PATH = "/api/v1/projects/p1/uses"
const PLACE = "network:a/b.nc#results/capacity"
const target = { address: PLACE, place: PLACE, title: "Capacity" }

const place = (over: Partial<DocumentUse>): DocumentUse => ({
  holder: "report",
  address: "report:r1#charts/d1",
  title: "Q3 review",
  pinned: false,
  session_id: null,
  ...over,
})
const HERE = place({ holder: "board", address: PLACE, title: "base" })

function mount(uses: DocumentUse[] = [HERE], status = 200, older = false) {
  const http = stubFetch()
  http.route(USES_PATH, status === 200 ? uses : { detail: "boom" }, status)
  const onSend = vi.fn()
  const onOpenSession = vi.fn()
  renderApp(
    <AdjustPrompt
      projectId="p1"
      sessionId="s1"
      target={{ ...target, older }}
      onSend={onSend}
      onOpenSession={onOpenSession}
    />,
    { stub: http },
  )
  const reads = () => http.requests.filter((r) => r.path === USES_PATH)
  return { http, onSend, onOpenSession, reads }
}

const open = () => userEvent.click(screen.getByRole("button", { name: "Adjust" }))
const type = (text: string) => userEvent.type(screen.getByRole("textbox"), text)
const send = async () => {
  const button = screen.getByRole("button", { name: "Send" })
  await waitFor(() => expect(button).toBeEnabled())
  await userEvent.click(button)
}

describe("AdjustPrompt", () => {
  it("asks for the uses only once opened, leaving out the asking chat", async () => {
    const { reads } = mount()
    expect(reads()).toHaveLength(0)

    await open()

    await waitFor(() => expect(reads()).toHaveLength(1))
    expect(Object.fromEntries(new URL(reads()[0].url).searchParams)).toEqual({
      address: PLACE,
      session_id: "s1",
    })
  })

  it("offers no choice when the asking place is the only one, and closes on send", async () => {
    const { onSend, reads } = mount([HERE])
    await open()
    await waitFor(() => expect(reads()).toHaveLength(1))
    await type("only the winter weeks")
    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled())
    expect(screen.queryByRole("button", { name: "Change only here" })).not.toBeInTheDocument()
    await type("{Enter}")

    await waitFor(() => expect(screen.queryByRole("textbox")).not.toBeInTheDocument())
    expect(onSend).toHaveBeenCalledExactlyOnceWith(
      `Adjust the chart "Capacity" (chart ${PLACE}): only the winter weeks`,
    )
  })

  it("names the other places by title and offers both choices, everywhere first", async () => {
    mount([
      HERE,
      place({}),
      place({ holder: "board", address: "network:c.nc#results/capacity", title: "stressed" }),
    ])
    await open()

    expect(await screen.findByRole("link", { name: /Q3 review/ })).toHaveAttribute(
      "href",
      "/projects/p1/reports/r1",
    )
    expect(screen.getByRole("link", { name: /stressed/ })).toHaveAttribute(
      "href",
      expect.stringContaining("c.nc"),
    )
    expect(screen.queryByText("base")).not.toBeInTheDocument()
    expect(screen.getByRole("button", { name: "Change everywhere" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
    expect(screen.getByRole("button", { name: "Change only here" })).toHaveAttribute(
      "aria-pressed",
      "false",
    )
  })

  it("puts the place in the message for a change only here", async () => {
    const { onSend } = mount([HERE, place({})])
    await open()
    await userEvent.click(await screen.findByRole("button", { name: "Change only here" }))
    await type("stack it")
    await send()

    expect(onSend).toHaveBeenCalledWith(
      `Adjust the chart "Capacity" (chart ${PLACE}, scope ${PLACE}): stack it`,
    )
  })

  it("lists a pinned use as keeping its version", async () => {
    mount([
      HERE,
      place({}),
      place({ address: null, holder: "chat", title: "Chat by ada", pinned: true }),
    ])
    await open()

    expect(await screen.findByText("Chat by ada")).toBeInTheDocument()
    expect(screen.getByText(/keeps its version/)).toBeInTheDocument()
  })

  it("offers no choice when every other use is pinned", async () => {
    const { reads } = mount([HERE, place({ pinned: true })])
    await open()
    await waitFor(() => expect(reads()).toHaveLength(1))
    await type("x")

    await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled())
    expect(screen.queryByText("Q3 review")).not.toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Change only here" })).not.toBeInTheDocument()
  })

  it.each([
    ["no other place", 200],
    ["unknown uses", 500],
  ])("starts an older pinned version at only here, with %s", async (_, status) => {
    const { onSend } = mount([HERE], status, true)
    await open()

    expect(await screen.findByRole("button", { name: "Change only here" })).toHaveAttribute(
      "aria-pressed",
      "true",
    )
    expect(screen.queryByText("Also used in")).not.toBeInTheDocument()
    await type("stack it")
    await send()

    expect(onSend).toHaveBeenCalledWith(
      `Adjust the chart "Capacity" (chart ${PLACE}, scope ${PLACE}): stack it`,
    )
  })

  it("opens the conversation of a chat use the owner can reach", async () => {
    const chat = place({ holder: "chat", address: null, title: "Capacity talk", session_id: "s2" })
    const { onOpenSession } = mount([HERE, chat])
    await open()

    await userEvent.click(await screen.findByRole("button", { name: /Capacity talk/ }))

    expect(onOpenSession).toHaveBeenCalledWith("s2")
  })

  it("says the uses could not be loaded and still sends, everywhere", async () => {
    const { onSend } = mount([], 500)
    await open()

    expect(await screen.findByRole("alert")).toHaveTextContent("Could not check")
    await type("stack it")
    await send()

    expect(onSend).toHaveBeenCalledWith(`Adjust the chart "Capacity" (chart ${PLACE}): stack it`)
  })

  it("holds Send until the uses answered", async () => {
    const { onSend, http } = mount()
    let answer = () => {}
    const held = new Promise<void>((resolve) => (answer = resolve))
    const fetched = globalThis.fetch
    vi.stubGlobal("fetch", async (request: Request) => {
      if (new URL(request.url).pathname === USES_PATH) await held
      return fetched(request)
    })
    await open()
    await type("stack it{Enter}")

    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled()
    expect(onSend).not.toHaveBeenCalled()

    answer()
    await send()
    expect(onSend).toHaveBeenCalledOnce()
    expect(http.requests.filter((r) => r.path === USES_PATH)).toHaveLength(1)
    vi.unstubAllGlobals()
  })

  it("names the icon variant Adjust in chat", () => {
    renderApp(
      <AdjustPrompt
        projectId="p1"
        target={target}
        onSend={vi.fn()}
        onOpenSession={vi.fn()}
        variant="icon"
      />,
      { stub: stubFetch() },
    )
    expect(screen.getByRole("button", { name: "Adjust in chat" })).toBeInTheDocument()
  })

  it("disables Send while the input is empty or whitespace", async () => {
    const { onSend, reads } = mount()
    await open()
    await waitFor(() => expect(reads()).toHaveLength(1))
    const button = screen.getByRole("button", { name: "Send" })
    expect(button).toBeDisabled()
    await type("   ")
    expect(button).toBeDisabled()
    expect(onSend).not.toHaveBeenCalled()
  })

  it("lists a chart's uses without a choice where no place asks", async () => {
    const http = stubFetch()
    http.route(USES_PATH, [place({})])
    const onSend = vi.fn()
    renderApp(
      <AdjustPrompt
        projectId="p1"
        target={{ kind: "chart", address: "chart:c1", title: "Capacity" }}
        onSend={onSend}
        onOpenSession={vi.fn()}
      />,
      { stub: http },
    )
    await open()
    expect(await screen.findByText("Q3 review")).toBeInTheDocument()
    expect(screen.queryByRole("button", { name: "Change only here" })).not.toBeInTheDocument()
    await type("stack it")
    await send()
    expect(onSend).toHaveBeenCalledWith('Adjust the chart "Capacity" (chart chart:c1): stack it')
  })

  it("sends the table form with no choice and reads no uses", async () => {
    const http = stubFetch()
    const onSend = vi.fn()
    renderApp(
      <AdjustPrompt
        projectId="p1"
        target={{ kind: "table", address: "table:t1", title: "Costs" }}
        onSend={onSend}
        onOpenSession={vi.fn()}
      />,
      { stub: http },
    )
    await open()
    expect(screen.getByRole("textbox").getAttribute("placeholder")).toBe("add a row per country")
    await type("add losses")
    await send()
    expect(onSend).toHaveBeenCalledWith('Adjust the table "Costs" (table table:t1): add losses')
    expect(http.requests.filter((r) => r.path === USES_PATH)).toHaveLength(0)
  })
})
