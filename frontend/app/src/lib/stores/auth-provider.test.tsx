/**
 * The session gate. Mode is driven by /version's auth capabilities first, then
 * /auth/me: an explicit auth.enabled:false is authenticated with no user, setup pending funnels
 * to /setup, and otherwise /auth/me answers 200 (authenticated) or 401
 * (anonymous). Anything else is "error" rather than a splash that spins forever.
 */
import { fireEvent, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"
import { api } from "@/lib/api/client"
import { NetworkError } from "@/lib/api/errors"
import { authKeys } from "@/lib/api/queries"
import { ME, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
import { readUserString, writeUserString } from "@/lib/user-storage"
import { useAuth } from "./auth"

function Probe() {
  const { mode, setupRequired, registrationEnabled, authEnabled, user } = useAuth()
  return (
    <>
      <span data-testid="mode">
        {mode}:{String(setupRequired)}:{String(registrationEnabled)}
      </span>
      <span data-testid="auth-off">
        {String(authEnabled)}:{String(user)}
      </span>
    </>
  )
}

// renderApp supplies the real AuthProvider; each test routes /version/ itself
// (and /auth/me when it differs from the default signed-in answer).
const renderAuth = () => {
  renderApp(<Probe />, { stub: http })
  return () => screen.getByTestId("mode").textContent
}

// Deliberately partial version bodies: the provider must survive stubs and old
// servers that omit the auth block, so these are routed with an explicit status
// to stay outside the schema check.
const versionWith = (auth: Record<string, boolean> | null) => ({
  version: "test",
  pypsa_version: "0",
  runs_enabled: false,
  agent: "unconfigured",
  node_models: {},
  agent_models: [],
  ...(auth ? { auth } : {}),
})

// jsdom has no PageTransitionEvent constructor, so `persisted` is set by hand.
const pageshow = (persisted: boolean) => {
  const ev = new Event("pageshow")
  Object.defineProperty(ev, "persisted", { value: persisted })
  return ev
}

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
  http.route("/api/v1/auth/me", ME)
})

describe("AuthProvider mode", () => {
  it("shows how to open a local app instead of any page without its token", async () => {
    http.route("/api/v1/version/", { detail: "Open the link", code: "local_token_required" }, 401)
    renderApp(<Probe />, { stub: http })
    expect(await screen.findByText("This app was opened without its link.")).toBeDefined()
    expect(screen.getByText("Open the link that pypsa-app printed in the terminal.")).toBeDefined()
    expect(screen.queryByTestId("mode")).toBeNull()
  })

  it("treats disabled auth as authenticated with no user and never reads /auth/me", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: false, registration_enabled: false, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "Not Found" }, 404)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    expect(screen.getByTestId("auth-off").textContent).toBe("false:null")
    expect(http.requests.filter((r) => r.path === "/api/v1/auth/me")).toEqual([])
  })

  it("does not read /auth/me while /version is pending", async () => {
    http.route("/api/v1/version/", () => new Promise(() => {}), 200)
    const mode = renderAuth()
    await waitFor(() => expect(http.requests.some((r) => r.path === "/api/v1/version/")).toBe(true))
    expect(mode()).toBe("loading:false:false")
    expect(http.requests.filter((r) => r.path === "/api/v1/auth/me")).toEqual([])
  })

  it("flags setup when no admin exists yet", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: true }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:true:false"))
  })

  it("treats 401 from /auth/me as signed out", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: true, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:false:true"))
  })

  it("reports an unreachable server instead of loading forever", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    http.route("/api/v1/auth/me", { detail: "boom" }, 500)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("error:false:false"))
  })

  it("stays authenticated when a background version refetch fails", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    const { client } = renderApp(<Probe />, { stub: http })
    await waitFor(() =>
      expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false"),
    )

    http.route("/api/v1/version/", { detail: "boom" }, 500)
    await client.invalidateQueries({ queryKey: authKeys.version() })
    await waitFor(() =>
      expect(http.requests.filter((r) => r.path === "/api/v1/version/").length).toBeGreaterThan(1),
    )
    expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false")
  })
})

describe("AuthProvider user binding", () => {
  const seen: string[] = []
  function Recorder() {
    const { mode, user } = useAuth()
    seen.push(`${mode}:${user?.id ?? "none"}`)
    return <Probe />
  }
  const signedIn = { enabled: true, registration_enabled: false, setup_required: false }

  beforeEach(() => {
    seen.length = 0
    http.route("/api/v1/version/", versionWith(signedIn), 200)
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    document.documentElement.hidden = false
  })

  it("binds the signed-in user's id", async () => {
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    writeUserString("k", "x")
    expect(localStorage.getItem("k:u1")).toBe("x")
  })

  it("binds the local user when auth is off", async () => {
    http.route("/api/v1/version/", versionWith({ ...signedIn, enabled: false }), 200)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    writeUserString("k", "x")
    expect(localStorage.getItem("k:local")).toBe("x")
  })

  it("binds nobody while signed out", async () => {
    http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("anonymous:false:false"))
    writeUserString("k", "x")
    expect(readUserString("k")).toBeNull()
  })

  it.each([
    ["another user", { ...ME, id: "u2" }, 200],
    ["nobody", { detail: "unauthorized" }, 401],
  ])("reloads once when the session now belongs to %s", async (_who, body, status) => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const { client } = renderApp(<Recorder />, { stub: http })
    await waitFor(() => expect(seen.at(-1)).toBe("authenticated:u1"))
    seen.length = 0

    http.route("/api/v1/auth/me", body, status)
    await client.invalidateQueries({ queryKey: authKeys.me() })
    await waitFor(() => expect(reload).toHaveBeenCalledTimes(1))
    expect(screen.getByTestId("mode").textContent).toBe("loading:false:false")
    expect(seen).not.toContain("authenticated:u2")
    expect(seen.filter((s) => s.startsWith("anonymous"))).toEqual([])
  })

  it("hides and reloads a page restored from the back-forward cache", async () => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))

    window.dispatchEvent(pageshow(true))
    expect(document.documentElement.hidden).toBe(true)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it("leaves a fresh page show alone", async () => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))

    window.dispatchEvent(pageshow(false))
    expect(document.documentElement.hidden).toBe(false)
    expect(reload).not.toHaveBeenCalled()
  })

  it.each([
    ["signs out", null],
    ["signs another user in", "u2"],
  ])("hides and reloads the page when another tab %s", async (_what, newValue) => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    expect(localStorage.getItem("pypsa-signed-in-user")).toBe("u1")

    window.dispatchEvent(new StorageEvent("storage", { key: "pypsa-signed-in-user", newValue }))
    expect(document.documentElement.hidden).toBe(true)
    expect(reload).toHaveBeenCalledTimes(1)
  })

  describe("when an unsaved edit holds up the reload and the user stays", () => {
    const notice = () => screen.findByText("You may have been signed out")
    const clickReload = () => fireEvent.click(screen.getByRole("button", { name: "Reload" }))
    const save = () => api.PUT("/api/v1/auth/password", { body: {} as never })
    let reload: ReturnType<typeof vi.fn>

    // As the browser does: the prompt comes up inside the reload, and staying cancels it.
    const holdUp = (e: Event) => e.preventDefault()
    beforeEach(() => {
      reload = vi.fn(() => window.dispatchEvent(new Event("beforeunload", { cancelable: true })))
      vi.stubGlobal("location", { ...window.location, reload })
      window.addEventListener("beforeunload", holdUp)
    })
    afterEach(() => window.removeEventListener("beforeunload", holdUp))

    async function signOutElsewhere() {
      const mode = renderAuth()
      await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
      window.dispatchEvent(
        new StorageEvent("storage", { key: "pypsa-signed-in-user", newValue: null }),
      )
      await notice()
    }

    it("covers the page and sends no write", async () => {
      await signOutElsewhere()
      expect(document.documentElement.hidden).toBe(false)
      expect(screen.queryByTestId("mode")).toBeNull()
      await expect(save()).rejects.toThrow(NetworkError)
      expect(http.requests.filter((r) => r.method === "PUT")).toEqual([])
    })

    it.each([
      ["another user", { ...ME, id: "u2" }, 200],
      ["nobody", { detail: "unauthorized" }, 401],
      ["an unknown user", { detail: "boom" }, 500],
    ])("stays covered and reloads for %s", async (_who, body, status) => {
      await signOutElsewhere()
      http.route("/api/v1/auth/me", body, status)
      clickReload()
      await waitFor(() => expect(reload).toHaveBeenCalledTimes(2))
      expect(screen.queryByTestId("mode")).toBeNull()
      expect(document.documentElement.hidden).toBe(false)
    })

    it("shows the page again once its user is signed in again", async () => {
      await signOutElsewhere()
      clickReload()
      expect((await screen.findByTestId("mode")).textContent).toBe("authenticated:false:false")
      expect(reload).toHaveBeenCalledTimes(1)
      http.route("/api/v1/auth/password", null, 200)
      await save()
      expect(http.requests.filter((r) => r.method === "PUT")).toHaveLength(1)
    })

    it("offers the way back after the session ended in this tab", async () => {
      const { client } = renderApp(<Probe />, { stub: http })
      await waitFor(() =>
        expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false"),
      )
      http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
      await client.invalidateQueries({ queryKey: authKeys.me() })
      await notice()

      http.route("/api/v1/auth/me", ME, 200)
      clickReload()
      expect((await screen.findByTestId("mode")).textContent).toBe("authenticated:false:false")
      expect(reload).toHaveBeenCalledTimes(1)
    })
  })

  it("keeps the page when another tab signs the same user in or stores something else", async () => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))

    const store = (key: string, newValue: string) =>
      window.dispatchEvent(new StorageEvent("storage", { key, newValue }))
    store("pypsa-signed-in-user", "u1")
    store("pypsa-theme", "u2")
    expect(reload).not.toHaveBeenCalled()
  })

  it("keeps the page when the session read fails after a sign-in", async () => {
    const reload = vi.fn()
    vi.stubGlobal("location", { ...window.location, reload })
    const { client } = renderApp(<Recorder />, { stub: http })
    await waitFor(() => expect(seen.at(-1)).toBe("authenticated:u1"))

    http.route("/api/v1/auth/me", { detail: "boom" }, 500)
    await client.invalidateQueries({ queryKey: authKeys.me() })
    expect(client.getQueryState(authKeys.me())?.status).toBe("error")
    expect(screen.getByTestId("mode").textContent).toBe("authenticated:false:false")
    expect(reload).not.toHaveBeenCalled()
  })
})

describe("AuthProvider version payload", () => {
  function Offers() {
    const {
      mode,
      agent,
      authEnabled,
      localFiles,
      feedbackEnabled,
      modelManagement,
      canConfigureModels,
      pixiAvailable,
      sharing,
    } = useAuth()
    const shown = {
      mode,
      agent,
      authEnabled,
      localFiles,
      feedbackEnabled,
      modelManagement,
      canConfigureModels,
      pixiAvailable,
      sharing,
    }
    return <pre data-testid="offers">{JSON.stringify(shown)}</pre>
  }
  const offers = () => JSON.parse(screen.getByTestId("offers").textContent)

  it("maps every offer of a full payload", async () => {
    http.route(
      "/api/v1/version/",
      {
        ...versionWith(null),
        agent: "ready",
        local_files: true,
        feedback_enabled: true,
        model_management: "settings_page",
        pixi_available: false,
        sharing: { instance_visible: true },
        auth: {
          enabled: true,
          registration_enabled: false,
          setup_required: false,
        },
      },
      200,
    )
    renderApp(<Offers />, { stub: http })
    await waitFor(() => expect(offers().mode).toBe("authenticated"))
    expect(offers()).toEqual({
      mode: "authenticated",
      agent: "ready",
      authEnabled: true,
      localFiles: true,
      feedbackEnabled: true,
      modelManagement: "settings_page",
      canConfigureModels: true,
      pixiAvailable: false,
      sharing: { instanceVisible: true },
    })
  })

  it("still reads /auth/me and offers only the defaults when the payload omits the optional blocks", async () => {
    http.route("/api/v1/version/", versionWith(null), 200)
    renderApp(<Offers />, { stub: http })
    await waitFor(() => expect(offers().mode).toBe("authenticated"))
    expect(http.requests.some((r) => r.path === "/api/v1/auth/me")).toBe(true)
    expect(offers()).toEqual({
      mode: "authenticated",
      agent: "unconfigured",
      authEnabled: false,
      localFiles: false,
      feedbackEnabled: false,
      modelManagement: null,
      canConfigureModels: false,
      pixiAvailable: true,
      sharing: { instanceVisible: false },
    })
  })
})
