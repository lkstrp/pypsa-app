/**
 * The instance settings page: a row per control kind, the pinned and boot
 * locks, save-on-change and save-on-blur, the inline refusal, the transport
 * toast, Reset and the restart notice.
 */
import { screen, waitFor } from "@testing-library/react"
import userEvent from "@testing-library/user-event"
import { beforeEach, describe, expect, it } from "vitest"
import type { InstanceSettingsResponse, SettingField, SettingWriteResponse } from "@/lib/api/types"
import { apiRequests, renderApp, stubFetch, toasts, type FetchStub } from "@/test/query-harness"
import { InstanceSettings } from "./InstanceSettings"

const LIST = "/api/v1/settings/instance"

const field = (name: string, patch: Partial<SettingField> = {}): SettingField => ({
  name,
  label: name,
  env_var: `PYPSA_APP_${name.toUpperCase()}`,
  category: "General",
  description: `About ${name}`,
  control: "string",
  options: null,
  nullable: false,
  editable: "live",
  scope: "both",
  source: "default",
  value: "",
  default: "",
  is_set: false,
  locked: false,
  locked_by: null,
  pending_restart: false,
  ...patch,
})

/** The answer to a write of `row`, with the credentials it cleared. */
const written = (row: SettingField, cleared: SettingField[] = []): SettingWriteResponse => ({
  ...row,
  cleared,
})

const LISTING = (fields: SettingField[]): InstanceSettingsResponse => ({
  categories: ["General", "Network"],
  fields,
})

let http: FetchStub

beforeEach(() => {
  http = stubFetch()
})

function setup(fields: SettingField[]) {
  http.route(LIST, LISTING(fields))
  return renderApp(<InstanceSettings />, { stub: http })
}

const writes = () => apiRequests(http).filter((r) => r.method === "PUT" || r.method === "DELETE")

describe("InstanceSettings rows", () => {
  it("renders the right control per kind, a set secret as Saved without its value", async () => {
    setup([
      field("flag", { control: "boolean", value: true, default: false }),
      field("count", { control: "integer", value: 3, default: 1 }),
      field("ratio", { control: "number", value: 0.5, default: 1 }),
      field("mode", {
        control: "enumeration",
        options: ["a", "b"],
        value: "a",
        default: "a",
      }),
      field("name", { control: "string", value: "x", default: "y" }),
      field("hosts", { control: "list", value: "a,b", default: "" }),
      field("blob", { control: "json", value: '{"a":1}', default: null }),
      field("token", {
        control: "secret",
        value: null,
        default: null,
        is_set: true,
      }),
    ])
    expect(await screen.findByRole("switch", { name: "flag" })).toBeInTheDocument()
    expect(screen.getByLabelText("count")).toHaveAttribute("type", "number")
    expect(screen.getByLabelText("ratio")).toHaveAttribute("type", "number")
    expect(screen.getByRole("combobox", { name: "mode" })).toBeInTheDocument()
    expect(screen.getByLabelText("name")).toHaveAttribute("type", "text")
    expect(screen.getByLabelText("hosts")).toHaveValue("a,b")
    expect(screen.getByLabelText("blob").tagName).toBe("TEXTAREA")
    const token = screen.getByLabelText<HTMLInputElement>("token")
    expect(token).toHaveAttribute("type", "password")
    expect(token.value).toBe("")
    expect(token.placeholder).toBe("Saved")
    // The empty list, the JSON field and the secret.
    expect(screen.getAllByText("Default none")).toHaveLength(3)
    expect(screen.getByText("PYPSA_APP_FLAG")).toBeInTheDocument()
    expect(screen.getByText("About flag")).toBeInTheDocument()
  })

  it("shows the humanized label as the default of an enumeration", async () => {
    setup([
      field("mode", {
        control: "enumeration",
        options: ["fast_mode", "slow_mode"],
        value: "slow_mode",
        default: "fast_mode",
      }),
    ])
    expect(await screen.findByText("Default Fast Mode")).toBeInTheDocument()
    expect(screen.queryByText(/fast_mode/)).not.toBeInTheDocument()
  })

  it("shows on/off as the default of booleans, Reset only when overridden and no restart notice", async () => {
    setup([
      field("flag", {
        control: "boolean",
        value: true,
        default: false,
        source: "override",
      }),
      field("other", { control: "boolean", value: true, default: true }),
    ])
    await screen.findByRole("switch", { name: "flag" })
    expect(screen.getByText("Default off")).toBeInTheDocument()
    expect(screen.getByText("Default on")).toBeInTheDocument()
    expect(screen.getAllByRole("button", { name: "Reset" })).toHaveLength(1)
    expect(screen.queryByRole("alert")).toBeNull()
  })

  it("says a restart field applies after a restart", async () => {
    setup([field("port", { editable: "restart" }), field("live")])
    await screen.findByLabelText("port")
    expect(screen.getAllByText("applies after a restart")).toHaveLength(1)
  })

  it("switches the category from a rail that is a column from md up", async () => {
    setup([field("one"), field("two", { category: "Network" })])
    await screen.findByLabelText("one")
    expect(screen.queryByLabelText("two")).toBeNull()
    expect(screen.getByRole("tablist")).toHaveAttribute("aria-orientation", "vertical")
    await userEvent.click(screen.getByRole("tab", { name: "Network" }))
    expect(screen.getByLabelText("two")).toBeInTheDocument()
    expect(screen.queryByLabelText("one")).toBeNull()
  })

  it("lays the rail out as a row below md", async () => {
    const width = window.innerWidth
    window.innerWidth = 500
    try {
      setup([field("one"), field("two", { category: "Network" })])
      await screen.findByLabelText("one")
      expect(screen.getByRole("tablist")).not.toHaveAttribute("aria-orientation", "vertical")
    } finally {
      window.innerWidth = width
    }
  })
})

describe("InstanceSettings locks", () => {
  const tooltip = () => document.querySelector('[data-slot="tooltip-content"]')

  it("disables a pinned field and names the env var in the tooltip of a focusable lock", async () => {
    setup([field("pinned", { locked: true, source: "env" })])
    expect(await screen.findByLabelText("pinned")).toBeDisabled()
    expect(screen.getByLabelText(/^Locked: /)).toHaveAttribute("tabindex", "0")
    await userEvent.hover(screen.getByLabelText(/^Locked: /))
    await waitFor(() => expect(tooltip()).not.toBeNull())
    expect(tooltip()).toHaveTextContent("Set by PYPSA_APP_PINNED in the environment")
  })

  it("names the credential's variable on an address it locks", async () => {
    setup([
      field("url", {
        value: "https://a.test",
        locked: true,
        env_var: "PYPSA_APP_URL",
        locked_by: "PYPSA_APP_KEY",
      }),
    ])
    expect(
      await screen.findByLabelText("Locked while PYPSA_APP_KEY is set in the environment"),
    ).toBeInTheDocument()
  })

  it("says which credential a new address cleared and drops its Saved placeholder", async () => {
    const password = field("password", {
      label: "SMTP password",
      control: "secret",
      value: null,
      is_set: true,
    })
    setup([field("host", { value: "a" }), password])
    http.route(
      "/api/v1/settings/instance/host",
      written(field("host", { value: "b" }), [{ ...password, is_set: false }]),
    )
    const secret = await screen.findByLabelText("SMTP password")
    expect(secret).toHaveAttribute("placeholder", "Saved")
    expect(secret).toHaveAttribute("autocomplete", "new-password")
    const host = screen.getByLabelText("host")
    await userEvent.clear(host)
    await userEvent.type(host, "b{Enter}")
    await waitFor(() => expect(secret).not.toHaveAttribute("placeholder"))
    expect(toasts().map((t) => t.message)).toEqual([
      "SMTP password cleared. Enter it again for the new address.",
    ])
  })

  it("disables a boot field and says it is read at boot", async () => {
    setup([field("booted", { editable: "boot", locked: true })])
    expect(await screen.findByLabelText("booted")).toBeDisabled()
    await userEvent.hover(screen.getByLabelText(/^Locked: /))
    await waitFor(() => expect(tooltip()).not.toBeNull())
    expect(tooltip()).toHaveTextContent("Read at boot from PYPSA_APP_BOOTED")
  })
})

describe("InstanceSettings saving", () => {
  it("writes a switch on toggle", async () => {
    setup([field("flag", { control: "boolean", value: false, default: false })])
    http.route(
      "/api/v1/settings/instance/flag",
      written(field("flag", { control: "boolean", value: true })),
    )
    await userEvent.click(await screen.findByRole("switch", { name: "flag" }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({ method: "PUT", body: { value: true } })
  })

  it("writes a text input on blur and on Enter, not when unchanged", async () => {
    setup([field("name", { value: "x" }), field("other", { value: "y" })])
    http.route("/api/v1/settings/instance/name", written(field("name", { value: "xa" })))
    http.route("/api/v1/settings/instance/other", written(field("other", { value: "yb" })))
    const name = await screen.findByLabelText("name")
    await userEvent.click(name)
    await userEvent.tab()
    expect(writes()).toHaveLength(0)

    await userEvent.type(name, "a")
    await userEvent.tab()
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({
      path: "/api/v1/settings/instance/name",
      body: { value: "xa" },
    })

    await userEvent.type(screen.getByLabelText("other"), "b{Enter}")
    await waitFor(() => expect(writes()).toHaveLength(2))
    expect(writes()[1]).toMatchObject({ body: { value: "yb" } })
  })

  it("writes null for a blank nullable field and nothing for a blank secret", async () => {
    setup([
      field("opt", { nullable: true, value: "x" }),
      field("token", {
        control: "secret",
        value: null,
        default: null,
        is_set: true,
      }),
    ])
    http.route(
      "/api/v1/settings/instance/opt",
      written(field("opt", { nullable: true, value: null })),
    )
    const opt = await screen.findByLabelText("opt")
    await userEvent.clear(opt)
    await userEvent.tab()
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]?.body).toEqual({ value: null })

    await userEvent.click(screen.getByLabelText("token"))
    await userEvent.tab()
    expect(writes()).toHaveLength(1)
  })

  it("shows invalid JSON inline without a request", async () => {
    setup([field("blob", { control: "json", value: "{}", default: null })])
    const area = await screen.findByLabelText("blob")
    await userEvent.clear(area)
    await userEvent.type(area, "nope")
    await userEvent.tab()
    expect(await screen.findByText("Not valid JSON")).toBeInTheDocument()
    expect(writes()).toHaveLength(0)
  })

  it("shows a refusal under the control, keeps the typed value and clears it on edit", async () => {
    setup([field("name", { value: "x" })])
    http.route("/api/v1/settings/instance/name", { detail: "name: must not contain spaces" }, 422)
    const name = await screen.findByLabelText("name")
    await userEvent.type(name, " y")
    await userEvent.tab()
    expect(await screen.findByText("must not contain spaces")).toBeInTheDocument()
    expect(name).toHaveValue("x y")
    expect(toasts()).toHaveLength(0)
    await userEvent.type(name, "z")
    expect(screen.queryByText("must not contain spaces")).toBeNull()
  })

  it("toasts a server error", async () => {
    setup([field("name", { value: "x" })])
    http.route("/api/v1/settings/instance/name", { detail: "boom" }, 500)
    await userEvent.type(await screen.findByLabelText("name"), "a{Enter}")
    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()[0]?.kind).toBe("error")
  })

  it("toasts a server error and retries the same text after it", async () => {
    setup([field("name", { value: "x" })])
    const name = await screen.findByLabelText("name")
    http.route("/api/v1/settings/instance/name", { detail: "boom" }, 500)
    await userEvent.type(name, "a{Enter}")
    await waitFor(() => expect(toasts()).toHaveLength(1))
    expect(toasts()[0]?.kind).toBe("error")
    http.route("/api/v1/settings/instance/name", written(field("name", { value: "xa" })))
    await userEvent.click(name)
    await userEvent.tab()
    await waitFor(() => expect(writes()).toHaveLength(2))
  })

  it("shows a refused reset under the control", async () => {
    setup([field("name", { value: "x", default: "d", source: "override" })])
    http.route("/api/v1/settings/instance/name", { detail: "name: cannot reset now" }, 422)
    await userEvent.click(await screen.findByRole("button", { name: "Reset" }))
    expect(await screen.findByText("cannot reset now")).toBeInTheDocument()
    expect(toasts()).toHaveLength(0)
  })

  it("clears a switch refusal on the next attempt", async () => {
    setup([field("flag", { control: "boolean", value: false, default: false })])
    const sw = await screen.findByRole("switch", { name: "flag" })
    http.route("/api/v1/settings/instance/flag", { detail: "flag: not allowed" }, 422)
    await userEvent.click(sw)
    expect(await screen.findByText("not allowed")).toBeInTheDocument()
    http.route(
      "/api/v1/settings/instance/flag",
      written(field("flag", { control: "boolean", value: true })),
    )
    await userEvent.click(sw)
    await waitFor(() => expect(screen.queryByText("not allowed")).toBeNull())
  })

  it("humanizes enumeration option labels", async () => {
    setup([
      field("mode", {
        control: "enumeration",
        options: ["unsafe_process", "microvm"],
        value: "microvm",
        default: "microvm",
      }),
    ])
    const trigger = await screen.findByRole("combobox", { name: "mode" })
    expect(trigger).toHaveTextContent("Microvm")
    await userEvent.click(trigger)
    expect(await screen.findByRole("option", { name: "Unsafe Process" })).toBeInTheDocument()
  })

  it("shows the error state when the list fails to load", async () => {
    http.route(LIST, { detail: "Settings unavailable" }, 500)
    renderApp(<InstanceSettings />, { stub: http })
    expect(await screen.findByText("Settings unavailable")).toBeInTheDocument()
  })

  it("shows a skeleton while loading", () => {
    http.route(LIST, new Promise(() => {}) as never)
    const { container } = renderApp(<InstanceSettings />, { stub: http })
    expect(container.querySelector("[aria-busy=true]")).not.toBeNull()
  })

  it("resets an override through DELETE", async () => {
    setup([field("name", { value: "x", default: "d", source: "override" })])
    http.route("/api/v1/settings/instance/name", written(field("name", { value: "d" })))
    await userEvent.click(await screen.findByRole("button", { name: "Reset" }))
    await waitFor(() => expect(writes()).toHaveLength(1))
    expect(writes()[0]).toMatchObject({
      method: "DELETE",
      path: "/api/v1/settings/instance/name",
    })
  })
})

describe("InstanceSettings restart notice", () => {
  it("lists the fields pending a restart", async () => {
    setup([
      field("a", { label: "Alpha", pending_restart: true }),
      field("b", { label: "Beta", pending_restart: true }),
      field("c", { label: "Gamma" }),
    ])
    expect(await screen.findByRole("alert")).toHaveTextContent("Restart to apply Alpha, Beta")
  })
})
