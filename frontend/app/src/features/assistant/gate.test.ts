import { describe, expect, it } from "vitest"
import type { AgentState, ModelManagement } from "@/lib/stores/auth"
import { assistantGate, type AssistantGate, type ChatListState } from "./gate"

const agents: AgentState[] = ["ready", "unconfigured"]
const pixis = [true, false]
const modes: ModelManagement[] = ["settings_dialog", "admin_page", null]
const lists: ChatListState[] = ["pending", "empty", "some"]

const grid = agents.flatMap((agent) =>
  pixis.flatMap((pixiAvailable) =>
    modes.flatMap((modelManagement) =>
      lists.map((list) => ({ agent, pixiAvailable, modelManagement, list })),
    ),
  ),
)

describe("assistantGate", () => {
  it.each(grid)(
    "agent $agent, pixi $pixiAvailable, $modelManagement, list $list",
    ({ agent, pixiAvailable, modelManagement, list }) => {
      const condition = agent === "unconfigured" || !pixiAvailable
      const expected: AssistantGate["kind"] =
        !condition || list === "some" ? "none" : list === "pending" ? "undecided" : "gate"
      const gate = assistantGate({ agent, pixiAvailable, modelManagement, list })
      expect(gate.kind).toBe(expected)
      if (gate.kind === "gate") {
        expect(gate.pixi).toBe(!pixiAvailable)
        expect(gate.model === null).toBe(agent === "ready")
      }
    },
  )

  it.each([
    [
      "settings_dialog",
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

  it("shows the pixi notice alone when only pixi is missing", () => {
    expect(
      assistantGate({ agent: "ready", pixiAvailable: false, modelManagement: null, list: "empty" }),
    ).toEqual({ kind: "gate", model: null, pixi: true })
  })
})
