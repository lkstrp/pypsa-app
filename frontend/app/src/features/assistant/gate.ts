/**
 * When the project assistant panel shows its setup gate in place of the chat.
 * Existing chats stay readable, so the gate waits for the chat list to load.
 */
import type { AgentState, ModelManagement } from "@/stores/auth"

/** The project's chat list, loading or loaded empty or not. A failed load throws to the boundary. */
export type ChatListState = "pending" | "empty" | "some"

/** The model half of the gate, with `action` the button label or null for no button. */
export interface ModelGate {
  title: string
  description: string
  action: string | null
}

export type AssistantGate =
  | { kind: "undecided" }
  | { kind: "none" }
  | { kind: "gate"; model: ModelGate | null; pixi: boolean }

function modelGate(modelManagement: ModelManagement): ModelGate {
  if (modelManagement === "settings_dialog")
    return {
      title: "No model connected",
      description: "Connect a model to start chatting.",
      action: "Connect a model",
    }
  if (modelManagement === "admin_page")
    return {
      title: "Configure a model",
      description: "Enable a model to start chatting.",
      action: "Manage models",
    }
  return {
    title: "Assistant not configured",
    description: "Ask your admin to enable a model.",
    action: null,
  }
}

/** What the panel shows in place of the chat, if anything. */
export function assistantGate({
  agent,
  pixiAvailable,
  modelManagement,
  list,
}: {
  agent: AgentState
  pixiAvailable: boolean
  modelManagement: ModelManagement
  list: ChatListState
}): AssistantGate {
  const unconfigured = agent === "unconfigured"
  if ((!unconfigured && pixiAvailable) || list === "some") return { kind: "none" }
  if (list === "pending") return { kind: "undecided" }
  return {
    kind: "gate",
    model: unconfigured ? modelGate(modelManagement) : null,
    pixi: !pixiAvailable,
  }
}
