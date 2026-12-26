import { describe, expect, it } from "vitest"
import type { AgentState } from "@/lib/stores/auth"
import { assistantGate, type ChatListState } from "./gate"

describe("assistantGate", () => {
  // What shows per agent, pixi and chat list. A gate names whether it covers the model and pixi.
  it.each<[AgentState, boolean, ChatListState, string]>([
    ["ready", true, "pending", "none"],
    ["ready", true, "empty", "none"],
    ["ready", true, "some", "none"],
    ["ready", false, "pending", "undecided"],
    ["ready", false, "empty", "gate: pixi"],
    ["ready", false, "some", "none"],
    ["unconfigured", true, "pending", "undecided"],
    ["unconfigured", true, "empty", "gate: model"],
    ["unconfigured", true, "some", "none"],
    ["unconfigured", false, "pending", "undecided"],
    ["unconfigured", false, "empty", "gate: model pixi"],
    ["unconfigured", false, "some", "none"],
  ])("with a %s agent, pixi %s and a list %s shows %s", (agent, pixiAvailable, list, expected) => {
    const gate = assistantGate({ agent, pixiAvailable, modelManagement: "admin_page", list })
    const covers = gate.kind === "gate" && [gate.model && "model", gate.pixi && "pixi"]
    expect(covers ? `gate: ${covers.filter(Boolean).join(" ")}` : gate.kind).toBe(expected)
  })

  it.each([
    [
      "settings_page",
      {
        title: "No model connected",
        description: "Connect a model to start chatting.",
        action: "Connect a model",
      },
    ],
    [
      "admin_page",
      {
        title: "Configure a model",
        description: "Enable a model to start chatting.",
        action: "Manage models",
      },
    ],
    [
      null,
      {
        title: "Assistant not configured",
        description: "Ask your admin to enable a model.",
        action: null,
      },
    ],
  ] as const)("words the model gate for %s", (modelManagement, model) => {
    expect(
      assistantGate({ agent: "unconfigured", pixiAvailable: true, modelManagement, list: "empty" }),
    ).toEqual({ kind: "gate", model, pixi: false })
  })
})
