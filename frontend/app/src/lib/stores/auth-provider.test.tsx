/**
 * The session gate. Mode is driven by /version's auth capabilities first, then
 * /auth/me: an explicit auth.enabled:false is authenticated with no user, setup pending funnels
 * to /setup, and otherwise /auth/me answers 200 (authenticated) or 401
 * (anonymous). Anything else is "error" rather than a splash that spins forever.
 */
import { screen, waitFor } from "@testing-library/react"
import { beforeEach, describe, expect, it } from "vitest"
import { authKeys } from "@/lib/api/queries"
import { ME, renderApp, stubFetch, type FetchStub } from "@/test/query-harness"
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

  it("re-reads the session when the page is restored from the back-forward cache", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))

    http.route("/api/v1/auth/me", { detail: "unauthorized" }, 401)
    window.dispatchEvent(pageshow(true))
    await waitFor(() => expect(mode()).toBe("anonymous:false:false"))
  })

  it("does not re-read the session on a fresh page show", async () => {
    http.route(
      "/api/v1/version/",
      versionWith({ enabled: true, registration_enabled: false, setup_required: false }),
      200,
    )
    const mode = renderAuth()
    await waitFor(() => expect(mode()).toBe("authenticated:false:false"))
    const meReads = () => http.requests.filter((r) => r.path === "/api/v1/auth/me").length
    const before = meReads()

    window.dispatchEvent(pageshow(false))
    await new Promise((r) => setTimeout(r, 50))
    expect(meReads()).toBe(before)
  })
})

describe("AuthProvider version payload", () => {
  function Offers() {
    const {
      mode,
      agent,
      authEnabled,
      passwordLoginEnabled,
      oidcEnabled,
      oidcProviderName,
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
      passwordLoginEnabled,
      oidcEnabled,
      oidcProviderName,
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
        sharing: { instance_visible: true, member_lookup: false },
        auth: {
          enabled: true,
          registration_enabled: false,
          setup_required: false,
          password_login_enabled: false,
          oidc_enabled: true,
          oidc_provider_name: "Okta",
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
      passwordLoginEnabled: false,
      oidcEnabled: true,
      oidcProviderName: "Okta",
      localFiles: true,
      feedbackEnabled: true,
      modelManagement: "settings_page",
      canConfigureModels: true,
      pixiAvailable: false,
      sharing: { instanceVisible: true, memberLookup: false },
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
      passwordLoginEnabled: true,
      oidcEnabled: false,
      oidcProviderName: null,
      localFiles: false,
      feedbackEnabled: false,
      modelManagement: null,
      canConfigureModels: false,
      pixiAvailable: true,
      sharing: { instanceVisible: false, memberLookup: false },
    })
  })
})
