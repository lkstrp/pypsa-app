/** ChatPane tests: ChatPane.composer.test.tsx. */
import { useEffect, useState } from "react"
import { act, screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { describe, expect, it } from "vitest"
import { renderApp } from "@/test/query-harness"
import {
  Host,
  MESSAGES_PATH,
  assistantMessage,
  holdBack,
  http,
  isSend,
  session,
  settled,
  setup,
  source,
  installChatPaneLifecycle,
  userMessage,
} from "./chat-pane.test.fixtures"
import { LAYOUT_APPLIED_KEY } from "@/workspace/assistant-layout/controller"
import { requestChatMessage } from "./sessions"

installChatPaneLifecycle()

// On a loaded CI runner the stream's snapshot and frame flush can take past the 5s default to render.
const SLOW = { timeout: 15_000 }

describe("ChatPane composer", () => {
  const failed = [userMessage("Compare my networks"), assistantMessage({ status: "error" })]

  it("renders the attach and dictate affordances in the toolbar", async () => {
    setup({ messages: [] })

    expect(await screen.findByRole("button", { name: "Attach" })).toBeTruthy()
    expect(screen.getByRole("button", { name: "Dictate" })).toBeTruthy()
  })

  it("has no Study toggle or slash menu, and sends `/study x` as literal text", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    expect(screen.queryByRole("button", { name: /study/i })).toBeNull()

    http.reply({ message_id: "m9" })
    await userEvent.type(box, "/study x")
    expect(screen.queryByRole("listbox", { name: "Skills" })).toBeNull()
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(http.requests.some(isSend)).toBe(true))
    const body = http.requests.find(isSend)?.body as Record<string, unknown>
    expect(body.content).toBe("/study x")
    expect("skill" in body).toBe(false)
  })

  it("shows Stop once the sent turn's queued frame lands, and cancels the session with it", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

    http.reply({ message_id: "m9" })
    await userEvent.type(box, "hi{enter}")
    await waitFor(() => expect(http.requests.some(isSend)).toBe(true))
    await waitFor(() => expect(box).toHaveValue(""))
    // The send alone changes nothing on screen: the stream announces the turn.
    expect(screen.queryByRole("button", { name: "Stop" })).toBeNull()

    act(() => {
      source().emit({
        event: "message",
        message: userMessage("hi", { id: "u9" }),
      })
      source().emit({
        event: "message",
        message: assistantMessage({
          id: "m9",
          status: "queued",
          prompt_id: "u9",
        }),
      })
    })
    const stop = await screen.findByRole("button", { name: "Stop" }, SLOW)
    expect(screen.getByText("hi")).toBeTruthy()
    expect(screen.getByRole("status", { name: "Thinking" })).toBeTruthy()

    http.route("/api/v1/agent/sessions/s1/cancel", { cancelled: true })
    await userEvent.click(stop)
    await waitFor(() =>
      expect(
        http.requests.some(
          (r) => r.method === "POST" && r.path === "/api/v1/agent/sessions/s1/cancel",
        ),
      ).toBe(true),
    )
  }, 30_000)

  it("marks the session watched before a follow-up message posts", async () => {
    setup({ messages: [] })
    await settled()
    let watchedAtPost: string | null = null
    http.route(
      MESSAGES_PATH,
      () => {
        watchedAtPost = localStorage.getItem(LAYOUT_APPLIED_KEY)
        return { message_id: "m9" }
      },
      200,
    )
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "Follow up")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(http.requests.some(isSend)).toBe(true))
    expect(JSON.parse(watchedAtPost ?? "null")).toEqual({ s1: [] })
  })

  it("clears on a send that lands and keeps the text on one that does not", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "First question")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(http.requests.filter(isSend).length).toBe(1))
    expect(box).toHaveValue("First question")

    http.reply({ message_id: "m9" })
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("refocuses the composer after the send's disabled blip", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

    http.reply({ message_id: "m9" })
    holdBack(MESSAGES_PATH, 150, "POST")
    await userEvent.type(box, "First question{enter}")
    await waitFor(() => expect(box).toBeDisabled())

    // The browser drops focus from a disabled element. jsdom neither does that
    // nor lets a disabled element blur, so park focus on the body by hand.
    document.body.tabIndex = -1
    document.body.focus()
    document.body.removeAttribute("tabindex")

    await waitFor(() => expect(box).toHaveValue(""))
    await waitFor(() => expect(box).toHaveFocus())
  })

  it("leaves focus alone when the user moved it during a send", async () => {
    setup({ messages: [] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)

    http.reply({ message_id: "m9" })
    holdBack(MESSAGES_PATH, 150, "POST")
    await userEvent.type(box, "First question{enter}")
    await waitFor(() => expect(box).toBeDisabled())

    const elsewhere = screen.getByRole("button", { name: "Attach" })
    elsewhere.focus()

    await waitFor(() => expect(box).toHaveValue(""))
    await waitFor(() => expect(box).toBeEnabled())
    expect(elsewhere).toHaveFocus()
  })

  it("leaves a draft alone when a failed turn is retried", async () => {
    http.route(`${MESSAGES_PATH}/m2/regenerate`, { message_id: "m3" })
    setup({ messages: failed })
    const box = await screen.findByPlaceholderText(/ask/i)

    await userEvent.type(box, "A different thought")
    await userEvent.click(await screen.findByRole("button", { name: /retry/i }))

    await waitFor(() =>
      expect(http.requests.some((r) => r.path === `${MESSAGES_PATH}/m2/regenerate`)).toBe(true),
    )
    expect(box).toHaveValue("A different thought")
  })

  it("keeps the model picker rendered through a pending send", async () => {
    setup({ messages: [], agentModels: ["model-a", "model-b"] })
    await settled()
    const box = screen.getByPlaceholderText(/ask/i)
    expect(screen.getByTitle("model-a")).toBeTruthy()

    http.reply({ message_id: "m9" })
    holdBack(MESSAGES_PATH, 150, "POST")
    await userEvent.type(box, "First question{enter}")
    await waitFor(() => expect(box).toBeDisabled())
    expect(screen.getByTitle("model-a")).toBeTruthy()
  })

  describe("with no working model", () => {
    it("renders no model picker and shows the hint", async () => {
      setup({ agent: "unconfigured", agentModels: ["model-a", "model-b"] })

      await screen.findByPlaceholderText("No working model yet")
      expect(screen.queryByTitle("model-a")).toBeNull()
      expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
    })

    it("disables the composer and says so, linking an admin to the model settings", async () => {
      setup({ agent: "unconfigured", modelManagement: "admin_page" })

      const box = await screen.findByPlaceholderText("No working model yet")
      expect(box).toBeDisabled()
      const link = await screen.findByRole("link", { name: "Manage models" })
      expect(link).toHaveAttribute("href", "/admin/models")
    })

    it("tells a non-admin to ask an admin", async () => {
      setup({ agent: "unconfigured" })

      expect(await screen.findByPlaceholderText("No working model yet")).toBeDisabled()
      expect(screen.getByText("Ask an admin to enable a model")).toBeTruthy()
      expect(screen.queryByRole("link", { name: "Manage models" })).toBeNull()
    })
  })
})

let switchSession: (id: string) => void = () => {}

/** The pane for one session, switchable in place the way the panel's session picker does. */
function Switcher({ initial }: { initial: string }) {
  const [id, setId] = useState(initial)
  useEffect(() => {
    switchSession = setId
  }, [])
  return <Host key={id} sessionId={id} />
}

describe("ChatPane draft stash", () => {
  // The stash is module-level, so each test owns its session ids.
  const mount = (prefix: string) => {
    for (const id of [`${prefix}-a`, `${prefix}-b`]) {
      http.route(`/api/v1/agent/sessions/${id}`, session({ id }), 200)
    }
    const view = renderApp(<Switcher initial={`${prefix}-a`} />, { stub: http })
    const remount = (id: string) =>
      renderApp(<Switcher initial={id} />, { stub: http, client: view.client })
    return { view, remount, a: `${prefix}-a`, b: `${prefix}-b` }
  }
  /** The mount's requests for one session have gone out, as `settled` checks for s1. */
  const settledFor = async (id: string) => {
    await waitFor(() => {
      expect(
        http.requests.filter(
          (r) => r.method === "GET" && r.path === `/api/v1/agent/sessions/${id}`,
        ),
      ).toHaveLength(2)
      expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true)
    })
  }

  it("restores the draft after switching to another session and back", async () => {
    const { a, b } = mount("draft-switch")
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "Half a thought")

    act(() => switchSession(b))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")

    act(() => switchSession(a))
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Half a thought")
  })

  it("clears the draft on a send that lands", async () => {
    const { view, remount, a } = mount("draft-sent")
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
    http.reply({ message_id: "m9" })
    await userEvent.type(box, "Sent text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() => expect(box).toHaveValue(""))

    view.unmount()
    remount(a)
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the sent text in the disabled composer while the send is held", async () => {
    const { a } = mount("draft-held")
    await settledFor(a)
    const path = `/api/v1/agent/sessions/${a}/messages`
    http.route(path, { message_id: "m9" }, 200)
    holdBack(path, 300, "POST")
    const box = screen.getByPlaceholderText(/ask/i)
    await userEvent.type(box, "Held text")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))

    await waitFor(() => expect(box).toBeDisabled())
    expect(box).toHaveValue("Held text")
    await waitFor(() => expect(box).toHaveValue(""))
  })

  it("clears the draft when the pane unmounts before the send lands", async () => {
    const { view, remount, a } = mount("draft-midflight")
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
    http.reply({ message_id: "m9" })
    await userEvent.type(box, "In flight")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    view.unmount()
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    remount(a)
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("")
  })

  it("keeps the draft across a remount when the send is rejected", async () => {
    const { view, remount, a } = mount("draft-rejected")
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "Not sent")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    view.unmount()
    remount(a)
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Not sent")
  })

  /** Answers the session's sends with a 409 after a delay; a queued reply would go to the session GET. */
  const rejectLate = (id: string) => {
    const path = `/api/v1/agent/sessions/${id}/messages`
    http.route(path, { detail: "A turn is already running" }, 409)
    holdBack(path, 400, "POST")
  }
  /** Sends `text` from the composer, then switches away and back while the send is held. */
  const sendAndReturn = async (a: string, b: string, text: string) => {
    await settledFor(a)
    rejectLate(a)
    await userEvent.type(screen.getByPlaceholderText(/ask/i), text)
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    act(() => switchSession(b))
    act(() => switchSession(a))
  }

  it("shows a rejected send in the composer after switching away and back mid-send", async () => {
    const { a, b } = mount("draft-late-empty")
    await sendAndReturn(a, b, "Hello")

    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Hello"))
  })

  it("puts a late-rejected send in front of the text typed since", async () => {
    const { a, b } = mount("draft-late-typed")
    await sendAndReturn(a, b, "Hello")
    await userEvent.type(screen.getByPlaceholderText(/ask/i), "x")

    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Hello\n\nx"))
  })

  it("puts a late-rejected requested message in front of the text typed since", async () => {
    const { a, b } = mount("draft-late-requested")
    await settledFor(a)
    rejectLate(a)
    act(() => requestChatMessage("p1", "Hello"))
    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toBeDisabled())
    act(() => switchSession(b))
    act(() => switchSession(a))
    await userEvent.type(await screen.findByPlaceholderText(/ask/i), "x")

    await waitFor(() => expect(screen.getByPlaceholderText(/ask/i)).toHaveValue("Hello\n\nx"))
  })

  it("extends the restored text with the next keystroke", async () => {
    const { view, remount, a, b } = mount("draft-late-extend")
    await sendAndReturn(a, b, "Hello")
    const box = screen.getByPlaceholderText(/ask/i)
    await waitFor(() => expect(box).toHaveValue("Hello"))
    await userEvent.type(box, "!")
    expect(box).toHaveValue("Hello!")

    view.unmount()
    remount(a)
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("Hello!")
  })

  it("keeps the typed slash command in the draft when its send is rejected", async () => {
    const { view, remount, a } = mount("draft-rejected-skill")
    await settledFor(a)
    const box = screen.getByPlaceholderText(/ask/i)
    http.reply({ detail: "A turn is already running" }, 409)
    await userEvent.type(box, "/study plan it")
    await userEvent.click(screen.getByRole("button", { name: "Send" }))
    await waitFor(() =>
      expect(
        http.requests.some((r) => r.method === "POST" && r.path.endsWith(`${a}/messages`)),
      ).toBe(true),
    )

    view.unmount()
    remount(a)
    expect(await screen.findByPlaceholderText(/ask/i)).toHaveValue("/study plan it")
  })
})
